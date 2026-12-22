"""Phase 3D-4 monitoring and 3D-7 security boundaries (SYNTHETIC; no network)."""

import ast
import asyncio
import socket
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from pqp.market_data.providers.base import FeedType
from pqp.market_data.providers.config import load_providers_config
from pqp.market_data.realtime.engine import IngestionEngine, ProviderIngestConfig
from pqp.market_data.realtime.metrics import MetricsRegistry
from tests.fakes.streams import Clock, FakeSource
from tests.unit.p3d.helpers import ref, until

ROOT = Path(__file__).resolve().parents[3]
REALTIME = ROOT / "src/pqp/market_data/realtime"


def run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


def cfg(source: FakeSource, **kw: Any) -> ProviderIngestConfig:
    return ProviderIngestConfig(
        provider=source.code,
        source=source,  # type: ignore[arg-type]
        symbols=(ref("AAPL", 1),),
        snapshot_interval_s=0.01,
        probe_interval_s=0.01,
        degrade_after=2,
        fail_after=3,
        **kw,
    )


# ---- D: metrics ------------------------------------------------------------------------------


def test_latency_distribution_unknown_and_events_per_minute() -> None:
    mono = {"t": 0.0}
    m = MetricsRegistry(lambda: mono["t"])
    for seconds in (0.5, 2, 30, 600, 1800, 7200):
        m.event("lb", timedelta(seconds=seconds))
    m.event("lb", None)
    m.event("lb", timedelta(seconds=-3))
    p = m.provider("lb")
    assert dict(p.latency) == {"<1s": 1, "<5s": 1, "<60s": 1, "<15m": 1, "<1h": 1, ">=1h": 1,
                               "negative": 1}  # fmt: skip
    assert p.latency_unknown == 1 and p.events == 8
    assert m.events_per_minute("lb") == 8
    mono["t"] = 61.0
    assert m.events_per_minute("lb") == 0  # derived on read from the window
    assert p.events == 8  # cumulative counter unchanged by the read


def test_snapshot_separates_cumulative_current_derived_and_is_pure() -> None:
    clock = Clock()
    m = MetricsRegistry()
    m.attempt("ib")
    m.failure("ib", clock(), "boom")
    m.connection("ib", "DISCONNECTED", clock())
    m.count("ib", "reconnects", 2)
    first = m.snapshot(clock())
    second = m.snapshot(clock())
    assert first == second  # reading changes nothing
    ib = first["providers"]["ib"]
    assert set(ib) == {"cumulative", "current", "derived"}
    assert ib["cumulative"]["failures"] == 1 and ib["cumulative"]["reconnects"] == 2
    assert ib["current"]["connection"] == "DISCONNECTED" and ib["current"]["last_disconnect"]
    report = m.health_report(clock())
    assert report["providers"]["ib"]["status"] == "DEGRADED"
    assert "stream disconnected" in report["providers"]["ib"]["reasons"]
    assert report["basis"].startswith("in-memory")


def test_engine_metrics_queue_stats_and_queries_make_no_calls() -> None:
    clock = Clock()
    src = FakeSource("longbridge", clock)

    async def go() -> IngestionEngine:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        engine.add_provider(cfg(src))
        await engine.start()
        await until(lambda: engine.metrics.provider("longbridge").events >= 3)
        await engine.stop()
        return engine

    engine = run(go())
    calls = src.calls
    for _ in range(20):  # repeated monitoring reads
        snap = engine.snapshot()
        report = engine.health_report()
    assert src.calls == calls  # no provider call (no network) from metric queries
    p = snap["providers"]["longbridge"]
    assert p["cumulative"]["attempts"] >= 3 and p["cumulative"]["successes"] >= 3
    assert p["current"]["state"] == "STOPPED" and p["current"]["last_success"]
    q = p["derived"]["queue"]
    assert q["capacity"] == 1000 and 0 <= q["utilization"] <= 1 and q["consumed"] >= 3
    assert {"wait_avg_s", "wait_max_s", "consume_rate_per_s", "overloads"} <= set(q)
    assert report["providers"]["longbridge"]["lifecycle"][-1]["to"] == "STOPPED"


def test_overload_is_visible_in_metrics() -> None:
    clock = Clock()
    src = FakeSource("longbridge", clock)

    async def go() -> dict[str, Any]:
        engine = IngestionEngine(clock=clock, tick_s=0.002)
        runner = engine.add_provider(cfg(src, queue_capacity=1))
        await runner.queue.stop_consumer()  # nothing consumes -> overload
        for i in range(5):
            runner.queue.offer(runner._quote_event(
                (await src.get_quotes((ref(f"S{i}", i),))).observations[0],
                __import__("pqp.market_data.realtime.queue", fromlist=["EventType"])
                .EventType.QUOTE_SNAPSHOT, None))  # fmt: skip
        return engine.health_report()

    report = run(go())
    reasons = report["providers"]["longbridge"]["reasons"]
    assert any("overload" in r for r in reasons) and any("full" in r for r in reasons)


def test_crosscheck_counts_divergence_and_non_comparability() -> None:
    clock = Clock()
    lb = FakeSource("longbridge", clock)
    ib = FakeSource("ibkr", clock, price=Decimal("103"))  # 3% apart -> DIVERGE
    rf_like = FakeSource("other", clock, feed=FeedType.UNKNOWN)  # unknown feed -> not comparable

    async def go() -> IngestionEngine:
        engine = IngestionEngine(clock=clock, tick_s=0.002, crosscheck_interval_s=0.01)
        for s in (lb, ib, rf_like):
            engine.add_provider(cfg(s))
        await engine.start()
        await until(lambda: engine.metrics.provider("ibkr").diverging >= 1
                    and engine.metrics.provider("other").not_comparable >= 1)  # fmt: skip
        await engine.stop()
        return engine

    engine = run(go())
    assert engine.metrics.provider("longbridge").diverging >= 1
    assert engine.crosscheck_findings


# ---- F: security -------------------------------------------------------------------------------


BLOCKED_TARGETS = [
    ("127.0.0.1", 7497),
    ("127.0.0.1", 4001),
    ("mcp.rockflow.ai", 443),
    ("openapi.longbridge.com", 443),
]  # IBKR ports and vendor hosts


@pytest.mark.parametrize("target", BLOCKED_TARGETS)
def test_network_is_blocked_for_every_target(target: tuple[str, int]) -> None:
    with pytest.raises(AssertionError, match="network connection"):
        socket.create_connection(target, timeout=0.01)
    s = socket.socket()
    try:
        with pytest.raises(AssertionError, match="network connection"):
            s.connect(target)
    finally:
        s.close()


def test_realtime_package_has_no_network_env_or_adapter_access() -> None:
    forbidden_imports = ("socket", "httpx", "pqp.market_data.providers.longbridge",
                         "pqp.market_data.providers.ibkr", "pqp.market_data.providers.rockflow",
                         "pqp.storage", "sqlalchemy", "longport", "ib_async")  # fmt: skip
    for path in REALTIME.glob("*.py"):
        text = path.read_text()
        assert "os.environ" not in text and "getenv" not in text and ".env" not in text, path
        for node in ast.walk(ast.parse(text)):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module or ""] if isinstance(node, ast.ImportFrom) else [])  # fmt: skip
            for name in names:
                assert not name.startswith(forbidden_imports), (path.name, name)


def test_real_providers_stay_disabled_and_rockflow_is_absent() -> None:
    cfg_file = load_providers_config(ROOT / "config/providers.yaml")
    for code, provider in cfg_file.providers.items():  # every configured vendor
        if code in ("yfinance", "internal"):  # the only phase-approved enabled entries
            continue
        assert not provider.enabled and provider.adapter is None, code
    assert "rockflow" not in cfg_file.providers


def test_fake_sources_hold_no_credentials() -> None:
    text = (ROOT / "tests/fakes/streams.py").read_text().lower()
    for word in ("token", "secret", "password", "api_key", "oauth"):
        assert word not in text
