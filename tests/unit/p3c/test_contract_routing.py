"""Phase 3C-1/5/8: unified contract, registry wiring, routing / failure isolation, limiter
event-loop safety and health (SYNTHETIC fakes only)."""

import asyncio
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from pqp.core.enums import Interval, ProviderState
from pqp.core.errors import ConfigurationError, MissingCredentialsError
from pqp.market_data.brokers.router import MarketDataRouter
from pqp.market_data.brokers.wiring import create_broker_source
from pqp.market_data.providers import ibkr, longbridge, rockflow
from pqp.market_data.providers.base import (
    BarsRequest,
    MarketDataSource,
    QuotesRequest,
    classify_bar_stamping,
    session_date_of,
)
from pqp.market_data.providers.config import (
    ProvidersConfig,
    RateLimit,
    load_providers_config,
)
from pqp.market_data.providers.errors import ProviderUnavailableError
from pqp.market_data.providers.registry import ProviderRegistry
from pqp.market_data.resilience import LimiterLoopError, RateLimiter, RateLimiterRegistry
from tests.fakes.brokers import (
    FakeIbkrBackend,
    FakeQuoteContext,
    McpRouter,
    lb_candle,
    lb_quote,
    longbridge_factory,
    naive,
    utc,
)
from tests.unit.p3c.helpers import NOW, no_wait, ref, run, settings

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "config" / "providers.yaml"
ADAPTERS = {"longbridge": "pqp.market_data.providers.longbridge:LongbridgeProvider",
            "ibkr": "pqp.market_data.providers.ibkr:IbkrProvider"}  # fmt: skip


def enabled_config() -> ProvidersConfig:
    """The real providers.yaml with Longbridge / IBKR enabled IN MEMORY ONLY."""
    cfg = load_providers_config(CONFIG)
    providers = dict(cfg.providers)
    for code, adapter in ADAPTERS.items():
        providers[code] = providers[code].model_copy(update={"enabled": True, "adapter": adapter})
    return ProvidersConfig(providers=providers)


async def token() -> str:
    return "ZZ-test-token"


def three_sources(lb_price: str = "190.10", ib_price: str = "190.12",
                  rf_price: str = "190.11") -> dict[str, MarketDataSource]:  # fmt: skip
    ts = utc(2026, 11, 20, 15, 0, 2)
    ctx = FakeQuoteContext(quotes={"AAPL.US": lb_quote("AAPL.US", lb_price, ts)})
    lbp = longbridge.LongbridgeProvider(settings(), api_factory=longbridge_factory(ctx),
                                        clock=lambda: NOW, feeds={"US": _rt()})  # fmt: skip
    backend = FakeIbkrBackend(
        contracts={"AAPL": {"conid": 1, "currency": "USD", "exchange": "NASDAQ", "market": "US"}}
    )
    backend.snapshots = {1: {"last": ib_price, "ts": int(ts.timestamp() * 1000), "md_type": 1}}
    ibp = ibkr.IbkrProvider(settings(), backend=backend, clock=lambda: NOW, sleep=no_wait)
    tick = {"price": rf_price, "timestamp": int(ts.timestamp() * 1000), "currency": "USD"}
    rfp = rockflow.RockFlowProvider(settings(), token_provider=token,
                                    transport=httpx.MockTransport(McpRouter(
                                        results={"get_latest_tick": tick})),
                                    clock=lambda: NOW)  # fmt: skip
    return {"longbridge": lbp, "ibkr": ibp, "rockflow": rfp}


def _rt() -> Any:
    from pqp.market_data.providers.base import FeedType

    return FeedType.REALTIME


SYMBOLS = {"longbridge": (ref("AAPL.US", 9),), "ibkr": (ref("AAPL", 9),),
           "rockflow": (ref("AAPL", 9, market="US"),)}  # fmt: skip


# ---- contract ---------------------------------------------------------------------------------


def test_three_providers_implement_one_contract() -> None:
    for cls in (longbridge.LongbridgeProvider, ibkr.IbkrProvider, rockflow.RockFlowProvider):
        assert issubclass(cls, MarketDataSource)
        for name in (
            "get_quotes",
            "get_historical_bars",
            "get_latest_price",
            "get_market_status",
            "get_provider_health",
            "fetch_quotes",
            "fetch_bars",
        ):
            assert callable(getattr(cls, name)), (cls, name)
    sources = three_sources()

    async def statuses() -> list[Any]:
        return [await s.get_market_status("US") for s in sources.values()]

    assert {s.session for s in run(statuses())} == {next(iter(run(statuses()))).session}


def test_registry_capability_paths_keep_lineage() -> None:
    src = three_sources()["ibkr"]

    async def both() -> Any:
        q = await src.fetch_quotes(QuotesRequest(symbols=(ref("AAPL", 9),)))
        return q

    result = run(both())
    assert result.records[0].instrument_id == 9 and result.batches[0].raw.source == "ibkr"


@pytest.mark.parametrize(("raw", "expected"), [
    (date(2026, 11, 20), date(2026, 11, 20)),
    ("2026-11-20", date(2026, 11, 20)),
    ("20261120", date(2026, 11, 20)),
    (naive(2026, 11, 20), date(2026, 11, 20)),  # zone-less = date label
    (utc(2026, 11, 20), date(2026, 11, 20)),  # 00:00 UTC = date label, not 19:00 New York
    (int(utc(2026, 11, 20).timestamp() * 1000), date(2026, 11, 20)),
    (utc(2026, 11, 21, 2, 0), date(2026, 11, 20)),  # real instant: exchange date (NY)
    (None, None),
])  # fmt: skip
def test_session_date_never_shifts_a_day(raw: Any, expected: date | None) -> None:
    from pqp.calendar import get_calendar

    assert session_date_of(raw, get_calendar("NYSE")) == expected


def test_bar_stamping_needs_session_evidence() -> None:
    from datetime import timedelta

    from pqp.calendar import get_calendar

    cal = get_calendar("NYSE")
    opens = [utc(2026, 11, 20, 14, 30) + timedelta(minutes=5 * i) for i in range(12)]
    assert classify_bar_stamping(Interval.M5, opens, cal)[0] == timedelta(0)
    ends = [t + timedelta(minutes=5) for t in opens]
    assert classify_bar_stamping(Interval.M5, ends, cal)[0] == timedelta(minutes=5)
    assert "no calendar" in classify_bar_stamping(Interval.M5, opens, None)[1]


# ---- registry wiring ----------------------------------------------------------------------


def test_disabled_brokers_are_refused_before_any_adapter_exists() -> None:
    registry = ProviderRegistry(load_providers_config(CONFIG), settings())
    for code in ("longbridge", "ibkr"):
        with pytest.raises(ConfigurationError, match="disabled"):
            create_broker_source(registry, code, RateLimiterRegistry())
        assert code not in registry._classes
    with pytest.raises(ValueError, match="registry-managed"):
        create_broker_source(registry, "rockflow", RateLimiterRegistry())
    assert "rockflow" not in load_providers_config(CONFIG).providers  # not a data_sources row


def test_enabled_in_memory_wiring_passes_independent_limiters() -> None:
    registry = ProviderRegistry(enabled_config(), settings())
    limiters = RateLimiterRegistry()
    lb = create_broker_source(registry, "longbridge", limiters,
                              api_factory=longbridge_factory(FakeQuoteContext()))  # fmt: skip
    ib = create_broker_source(registry, "ibkr", limiters, backend=FakeIbkrBackend())
    lb_limiter, ib_limiter = lb._limiter, ib._limiter  # type: ignore[attr-defined]
    assert lb_limiter is limiters.get("longbridge", ()) and ib_limiter is limiters.get("ibkr", ())
    assert lb_limiter is not ib_limiter  # each vendor keeps its own budget
    lb_cfg, ib_cfg = enabled_config().get("longbridge"), enabled_config().get("ibkr")
    assert lb_cfg.rate_limits != ib_cfg.rate_limits  # configured independently


def test_missing_longbridge_credentials_refused_by_registry() -> None:
    registry = ProviderRegistry(enabled_config(), settings(longport_app_key=None))
    with pytest.raises(MissingCredentialsError, match="LONGPORT_APP_KEY"):
        create_broker_source(registry, "longbridge", RateLimiterRegistry())


# ---- limiter event-loop safety (P2 I-11) ------------------------------------------------------


def test_limiter_cannot_be_reused_across_event_loops() -> None:
    limiter = RateLimiter([RateLimit(calls=100, per_seconds=1)])
    run(limiter.acquire())
    with pytest.raises(LimiterLoopError, match="another event loop"):
        run(limiter.acquire())  # even uncontended: refused, never a second budget


def test_one_registry_per_loop_and_concurrent_sharing_inside_a_loop() -> None:
    clock = {"t": 0.0}
    grants: list[float] = []

    async def sleep(s: float) -> None:
        clock["t"] += s
        await asyncio.sleep(0)

    async def scenario() -> None:
        limiters = RateLimiterRegistry(clock=lambda: clock["t"], sleep=sleep)
        shared = limiters.get("longbridge", [RateLimit(calls=10, per_seconds=1)])
        assert shared is not None

        async def task() -> None:
            await shared.acquire()
            grants.append(clock["t"])

        await asyncio.gather(*(task() for _ in range(25)))

    run(scenario())
    run(scenario())  # a NEW registry in a new loop is fine
    first = sorted(grants[:25])
    assert all(b - a >= 1 - 1e-9 for a, b in zip(first, first[10:], strict=False))


def test_limiter_outside_a_loop_is_rejected() -> None:
    limiter = RateLimiter([RateLimit(calls=1, per_seconds=1)])
    with pytest.raises(LimiterLoopError, match="running event loop"):
        limiter._bound_lock()


# ---- routing and failure isolation --------------------------------------------------------


def test_failover_and_isolation() -> None:
    sources = three_sources()
    lb = sources["longbridge"]
    lb._factory = lambda _s: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        ProviderUnavailableError("longbridge", "synthetic outage")
    )
    router = MarketDataRouter(sources, ["longbridge", "ibkr", "rockflow"])

    async def go() -> Any:
        first = await router.first_quote(SYMBOLS)
        everyone = await router.all_quotes(SYMBOLS)
        return first, everyone

    first, everyone = run(go())
    assert list(first.quotes) == ["ibkr"] and first.failures[0].source == "longbridge"
    assert set(everyone.quotes) == {"ibkr", "rockflow"}  # one outage, others unaffected
    assert [f.source for f in everyone.failures] == ["longbridge"]
    health = router.health()
    assert health["longbridge"].state is ProviderState.UNREACHABLE
    assert health["ibkr"].state is ProviderState.OK


def test_open_circuit_is_skipped() -> None:
    sources = three_sources()
    lb = sources["longbridge"]
    for _ in range(3):
        lb.health.failure(NOW, ProviderUnavailableError("longbridge", "x"))  # type: ignore[attr-defined]
    router = MarketDataRouter(sources, ["longbridge", "ibkr"])
    routed = run(router.first_quote(SYMBOLS))
    assert routed.failures[0].skipped and list(routed.quotes) == ["ibkr"]
    with pytest.raises(ValueError, match="unknown"):
        MarketDataRouter(sources, ["polygon"])


def test_all_bars_isolated_per_source() -> None:
    sources = three_sources()
    ctx = FakeQuoteContext(candles=[lb_candle(naive(2026, 11, 20), "1", "2", "1", "2")])
    sources["longbridge"] = longbridge.LongbridgeProvider(
        settings(), api_factory=longbridge_factory(ctx), clock=lambda: NOW
    )
    req = dict(interval=Interval.D1, start=utc(2026, 11, 20), end=utc(2026, 11, 21))
    router = MarketDataRouter(sources, ["longbridge", "ibkr"])
    routed = run(
        router.all_bars(
            {
                "longbridge": BarsRequest(symbol=ref("AAPL.US", 9), **req),
                "ibkr": BarsRequest(symbol=ref("AAPL", 9), **req),
            }
        )
    )  # type: ignore[arg-type]
    assert set(routed.bars) == {"longbridge", "ibkr"}
    assert routed.bars["longbridge"].bars and routed.bars["ibkr"].bars == ()
    assert isinstance(datetime.now, object)
