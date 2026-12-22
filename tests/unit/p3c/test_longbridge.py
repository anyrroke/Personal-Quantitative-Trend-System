"""Phase 3C-2: Longbridge adapter on a FAKE SDK (no network, no real credentials)."""

import ast
import asyncio
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from pqp.core.enums import Interval, PriceAdjustment, ProviderState
from pqp.core.errors import MissingCredentialsError
from pqp.core.models import Quote
from pqp.market_data.providers import longbridge as lb
from pqp.market_data.providers.base import (
    BarsRequest,
    ConnectionEvent,
    ConnectionState,
    FeedType,
    QuotesRequest,
    TimestampBasis,
)
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    NotSupportedError,
    ProviderUnavailableError,
    RateLimitedError,
)
from pqp.market_data.resilience import RateLimiter
from tests.fakes.brokers import (
    FakeOpenApiException,
    FakeQuoteContext,
    lb_candle,
    lb_quote,
    longbridge_factory,
    naive,
    utc,
)
from tests.unit.p3c.helpers import NOW, no_wait, ref, run, settings

SRC = Path(__file__).resolve().parents[3] / "src/pqp/market_data/providers/longbridge.py"


def provider(ctx: FakeQuoteContext, **kw: object) -> lb.LongbridgeProvider:
    return lb.LongbridgeProvider(
        settings(), api_factory=longbridge_factory(ctx), clock=lambda: NOW, sleep=no_wait, **kw
    )  # type: ignore[arg-type]


def test_quotes_are_normalized_with_feed_currency_and_lineage() -> None:
    ctx = FakeQuoteContext(quotes={
        "AAPL.US": lb_quote("AAPL.US", "190.5", utc(2026, 11, 20, 15, 0, 1)),
        "700.HK": lb_quote("700.HK", "400", naive(2026, 11, 20, 8, 0), prev="390"),
    })  # fmt: skip
    p = provider(ctx, feeds={"US": FeedType.REALTIME})
    batch = run(p.get_quotes((ref("AAPL.US", 1), ref("700.HK", 2), ref("AAPL.US", 3),
                              ref("MISS.US", 4))))  # fmt: skip
    by_id = {o.quote.instrument_id: o for o in batch.observations}
    us, hk = by_id[1], by_id[2]
    assert us.quote.last_price == Decimal("190.5") and us.currency == "USD"
    assert us.feed is FeedType.REALTIME and us.timestamp_basis is TimestampBasis.VENDOR_AWARE
    assert us.latency == timedelta(seconds=4)  # received 15:00:05 - event 15:00:01
    assert hk.currency == "HKD" and hk.feed is FeedType.UNKNOWN  # never assumed real time
    assert hk.timestamp_basis is TimestampBasis.VENDOR_NAIVE_LOCAL
    assert hk.quote.change == Decimal(10) and by_id[3].quote.last_price == Decimal("190.5")
    assert batch.unavailable == ("MISS.US: not returned by quote",)
    assert batch.raw[0].payload_json["quotes"][0]["last_done"] == "190.5"  # native kept
    assert len(ctx.calls) == 1  # one request for all symbols


def test_contract_paths_latest_price_and_fetch_quotes() -> None:
    ctx = FakeQuoteContext(
        quotes={"AAPL.US": lb_quote("AAPL.US", "190.5", utc(2026, 11, 20, 15, 0, 1))}
    )
    p = provider(ctx)
    latest = run(p.get_latest_price(ref("AAPL.US")))
    assert latest.price == Decimal("190.5") and latest.source_ts == utc(2026, 11, 20, 15, 0, 1)
    assert latest.received_at == NOW  # receive time is never the event time
    result = run(p.fetch_quotes(QuotesRequest(symbols=(ref("AAPL.US"),))))
    assert isinstance(result.records[0], Quote) and result.batches[0].raw.endpoint == "quote"
    with pytest.raises(DataFormatError):
        run(p.get_latest_price(ref("NONE.US")))


def test_daily_bars_are_anchored_to_the_session_open() -> None:
    ctx = FakeQuoteContext(candles=[
        lb_candle(naive(2026, 11, 18), "10", "12", "9", "11"),
        lb_candle(naive(2026, 11, 19), "11", "13", "10", "12"),
        lb_candle(naive(2026, 11, 20), "12", "14", "11", "13"),
    ])  # fmt: skip
    p = provider(ctx)
    series = run(p.get_historical_bars(BarsRequest(
        symbol=ref("AAPL.US"), interval=Interval.D1, start=utc(2026, 11, 18),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert [b.bar_start_ts for b in series.bars] == [
        utc(2026, 11, 18, 14, 30),
        utc(2026, 11, 19, 14, 30),
        utc(2026, 11, 20, 14, 30),
    ]
    assert series.timestamp_basis is TimestampBasis.VENDOR_SESSION_DATE
    assert series.feed is FeedType.HISTORICAL and series.currency == "USD"
    assert series.bars[0].close == Decimal(11) and series.adjustment is PriceAdjustment.NONE
    call = ctx.calls[0][1]
    assert call[1] == "Period.Day" and call[2] == "AdjustType.NoAdjust"
    assert call[5] == "TradeSessions.Intraday"


@pytest.mark.parametrize(("offset", "rule"), [(0, "bar start"), (5, "end-stamped")])
def test_intraday_start_or_end_stamping_is_detected(offset: int, rule: str) -> None:
    # a full first hour from the open: start-stamped begins AT 14:30, end-stamped at 14:35
    opens = [utc(2026, 11, 20, 14, 30) + timedelta(minutes=5 * i + offset) for i in range(12)]
    ctx = FakeQuoteContext(candles=[lb_candle(t, "10", "11", "9", "10") for t in opens])
    series = run(provider(ctx).get_historical_bars(BarsRequest(
        symbol=ref("AAPL.US"), interval=Interval.M5, start=utc(2026, 11, 20),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert rule in series.bar_time_rule
    assert series.bars[0].bar_start_ts == utc(2026, 11, 20, 14, 30)


def test_intraday_without_session_boundary_is_flagged_ambiguous() -> None:
    mid = [utc(2026, 11, 20, 16, 0) + timedelta(minutes=5 * i) for i in range(6)]
    ctx = FakeQuoteContext(candles=[lb_candle(t, "10", "11", "9", "10") for t in mid])
    series = run(provider(ctx).get_historical_bars(BarsRequest(
        symbol=ref("AAPL.US"), interval=Interval.M5, start=utc(2026, 11, 20),
        end=utc(2026, 11, 21))))  # fmt: skip
    assert "AMBIGUOUS" in series.bar_time_rule


def test_adjustment_mapping_and_unsupported_requests() -> None:
    ctx = FakeQuoteContext(candles=[lb_candle(naive(2026, 11, 20), "1", "1", "1", "1")])
    p = provider(ctx)
    req = dict(symbol=ref("AAPL.US"), interval=Interval.D1, start=utc(2026, 11, 20),
               end=utc(2026, 11, 21))  # fmt: skip
    run(
        p.get_historical_bars(
            BarsRequest(**req, adjustment=PriceAdjustment.SPLIT_DIVIDEND, extended_hours=True)
        )
    )  # type: ignore[arg-type]
    assert ctx.calls[-1][1][2] == "AdjustType.ForwardAdjust"
    assert ctx.calls[-1][1][5] == "TradeSessions.All"
    with pytest.raises(NotSupportedError, match="adjustment"):
        run(p.get_historical_bars(BarsRequest(**req, adjustment=PriceAdjustment.SPLIT)))  # type: ignore[arg-type]
    with pytest.raises(NotSupportedError, match="calendar"):  # HK daily: no break calendar
        run(p.get_historical_bars(BarsRequest(**{**req, "symbol": ref("700.HK")})))  # type: ignore[arg-type]


def test_vendor_cap_is_reported_as_possible_truncation() -> None:
    day = naive(2020, 1, 2)
    ctx = FakeQuoteContext(candles=[lb_candle(day, "1", "1", "1", "1")] * lb.MAX_CANDLES)
    series = run(provider(ctx).get_historical_bars(BarsRequest(
        symbol=ref("AAPL.US"), interval=Interval.D1, start=utc(2020, 1, 1),
        end=utc(2026, 1, 1))))  # fmt: skip
    assert series.unavailable and "truncated" in series.unavailable[0]


def test_errors_are_mapped_and_retries_reacquire_the_limiter() -> None:
    grants: list[int] = []

    class Counting(RateLimiter):
        async def acquire(self) -> None:
            await super().acquire()
            grants.append(1)

    ctx = FakeQuoteContext(
        quotes={"AAPL.US": lb_quote("AAPL.US", "1", utc(2026, 11, 20))},
        errors=[FakeOpenApiException(301606, "rate"), OSError("reset")],
    )
    p = provider(
        ctx,
        rate_limiter=Counting([RateLimit(calls=100, per_seconds=1)]),
        retry=RetryPolicy(max_attempts=3, base_delay_s=0.01, jitter=False),
    )
    assert run(p.get_quotes((ref("AAPL.US"),))).observations
    assert len(grants) == 3 and p.get_provider_health().state is ProviderState.OK
    assert isinstance(lb.map_error(FakeOpenApiException(301606, "x")), RateLimitedError)
    assert isinstance(lb.map_error(FakeOpenApiException(1, "invalid token")), AuthenticationError)
    assert isinstance(lb.map_error(FakeOpenApiException(301607, "x")), DataFormatError)
    assert isinstance(lb.map_error(TimeoutError()), ProviderUnavailableError)


def test_failure_without_retry_is_reported_in_health() -> None:
    ctx = FakeQuoteContext(errors=[FakeOpenApiException(1, "unauthorized token")])
    p = provider(ctx)
    with pytest.raises(AuthenticationError):
        run(p.get_quotes((ref("AAPL.US"),)))
    health = p.get_provider_health()
    assert health.state is ProviderState.MISSING_CREDENTIALS and health.details["basis"]


def test_missing_credentials_never_load_the_sdk() -> None:
    p = lb.LongbridgeProvider(settings(longport_access_token=None), clock=lambda: NOW)
    with pytest.raises(MissingCredentialsError, match="LONGPORT_ACCESS_TOKEN"):
        run(p.get_quotes((ref("AAPL.US"),)))
    health = run(p.verify())
    assert health.state is ProviderState.MISSING_CREDENTIALS and "zz-" not in str(health)


def test_symbol_format_is_validated_before_any_call() -> None:
    ctx = FakeQuoteContext()
    with pytest.raises(ValueError, match=r"ticker\.REGION"):
        run(provider(ctx).get_quotes((ref("AAPL"),)))
    assert ctx.calls == []


def test_market_status_uses_the_calendar() -> None:
    p = provider(FakeQuoteContext())
    us = run(p.get_market_status("us"))
    assert us.session is not None and us.session.value == "REGULAR" and us.basis == "calendar"
    hk = run(p.get_market_status("HK"))
    assert hk.session is None and hk.basis == "unknown"


def test_quote_stream_bridges_sdk_thread_pushes_and_resubscribes() -> None:
    ctx = FakeQuoteContext()
    p = provider(ctx)

    async def scenario() -> list[object]:
        await p.connect()
        await p.subscribe((ref("AAPL.US", 1), ref("AAPL.US", 2)))
        ctx.push_from_thread("AAPL.US", lb_quote("AAPL.US", "191", utc(2026, 11, 20, 15)))
        out: list[object] = []
        it = p.messages().__aiter__()
        for _ in range(4):  # CONNECTING, CONNECTED, 2 quotes (one per instrument)
            out.append(await asyncio.wait_for(it.__anext__(), 1))
        p.disconnected("synthetic drop")
        await p.connect()  # reconnect path re-subscribes what was subscribed
        await p.unsubscribe((ref("AAPL.US", 1),))
        return out

    msgs = run(scenario())
    states = [m.state for m in msgs if isinstance(m, ConnectionEvent)]
    quotes = [m for m in msgs if isinstance(m, Quote)]
    assert states == [ConnectionState.CONNECTING, ConnectionState.CONNECTED]
    assert {q.instrument_id for q in quotes} == {1, 2} and quotes[0].last_price == 191
    subscribes = [c for c in ctx.calls if c[0] == "subscribe"]
    assert len(subscribes) == 2 and subscribes[1][1][0] == ("AAPL.US",)  # re-subscribed
    assert ctx.calls[-1][0] == "unsubscribe" and p.get_provider_health().details["connected"]


def test_subscription_cap() -> None:
    p = provider(FakeQuoteContext())
    refs = tuple(ref(f"S{i}.US", i) for i in range(lb.MAX_SUBSCRIPTIONS + 1))
    with pytest.raises(NotSupportedError, match="cap"):
        run(p.subscribe(refs))


def test_adapter_is_quote_only_static() -> None:
    text = SRC.read_text()
    assert "TradeContext" not in text and "submit_order" not in text
    used = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                and node.value.id == "sdk":  # fmt: skip
            used.add(node.attr)
    assert used and used <= lb.SDK_ATTRIBUTES, used


def test_naive_sdk_times_are_the_machine_local_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live check 2026-12-22 (UTC+4 machine): the 09:30 ET bar came back as naive 18:30."""
    from datetime import UTC, datetime

    from tests.unit.p3c.conftest import set_tz

    set_tz(monkeypatch, "Asia/Dubai")
    ts, basis = lb._utc(naive(2026, 12, 21, 18, 30))
    assert ts == datetime(2026, 12, 21, 14, 30, tzinfo=UTC)
    assert basis is TimestampBasis.VENDOR_NAIVE_LOCAL
    aware, b2 = lb._utc(datetime(2026, 12, 21, 14, 30, tzinfo=UTC))
    assert aware.hour == 14 and b2 is TimestampBasis.VENDOR_AWARE
