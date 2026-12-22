"""IB Gateway detection and IBKR runtime wiring (Phase 3C-R3 A.2, 2026-12-13).

Detection is driven with injected probes (no real process table / socket); the late-join
hub test uses the REAL IbkrProvider over the in-memory FakeIbkrBackend (SYNTHETIC rows). None
of this is an IBKR connection: with a real gateway the state stays BLOCKED_NETWORK until a
read-only handshake succeeds."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from pqp.core.config import Settings
from pqp.core.enums import ProviderState
from pqp.market_data.live import HubConfig, LateFeed, LiveDataHub, QuoteFeed
from pqp.market_data.providers import ibkr
from pqp.market_data.providers.errors import ProviderUnavailableError
from pqp.market_data.resilience import HealthTracker
from pqp.runtime import data_sources as ds
from pqp.runtime import ibgateway as gw
from tests.fakes.brokers import FakeIbkrBackend
from tests.fakes.streams import Clock, FakeSource
from tests.unit.p3d.helpers import ref, until

INSTALLED = [Path("/Users/x/Jts/ibgateway/1050")]


def diag(port: int = 4002, host: str = "127.0.0.1", installs: Any = (), ps: Any = (),
         open_: bool = False, env: dict[str, str] | None = None) -> gw.GatewayProbe:  # fmt: skip
    return gw.diagnose(host, port, 7, env or {}, installs=lambda: list(installs),
                       processes=lambda: list(ps), port_check=lambda h, p: open_)  # fmt: skip


def test_each_gateway_state_is_reported_with_its_guidance() -> None:
    assert diag().state == gw.NOT_INSTALLED and gw.OFFICIAL_DOWNLOAD in diag().guide
    not_running = diag(installs=INSTALLED)
    assert not_running.state == gw.NOT_RUNNING and not_running.version == "10.50"
    ps = ["/Applications/IB Gateway 10.50/IB Gateway 10.50.app/Contents/MacOS/JavaApplicationStub"]
    assert diag(installs=INSTALLED, ps=["python scripts/ibgateway/check.py preinstall",
                                        "grep ibgateway"]).state == gw.NOT_RUNNING  # fmt: skip
    closed = diag(installs=INSTALLED, ps=ps)
    assert closed.state == gw.PORT_UNAVAILABLE and closed.process == "IB Gateway"
    ok = diag(installs=INSTALLED, ps=ps, open_=True)
    assert ok.state == gw.REACHABLE and ok.environment == "PAPER_BY_PORT_CONVENTION"
    assert ok.read_only == "NOT_VERIFIED"  # never claimed from a port check


def test_remote_hosts_and_live_ports_are_refused_before_any_check() -> None:
    called: list[str] = []
    probe = gw.diagnose("10.0.0.5", 4002, 1, {}, installs=lambda: called.append("i") or [],
                        processes=lambda: [], port_check=lambda h, p: True)  # fmt: skip
    assert probe.state == gw.CONFIG_REFUSED and called == []
    for port in (4001, 7496):
        assert diag(port=port, installs=INSTALLED, open_=True).state == gw.LIVE_NOT_AUTHORISED
    gateway = ["/Users/x/Jts/ibgateway/1050/jars/jts4launch.jar"]
    allowed = diag(port=4001, installs=INSTALLED, ps=gateway, open_=True,
                   env={"PQP_IBKR_ALLOW_LIVE": "1"})  # fmt: skip
    assert allowed.state == gw.REACHABLE and allowed.environment == "LIVE_BY_PORT_CONVENTION"
    assert gw.is_loopback("localhost") and gw.is_loopback("::1") and not gw.is_loopback("0.0.0.0")


def test_tws_is_recognised_and_install_scan_reads_the_jts_tree(tmp_path: Path) -> None:
    (tmp_path / "Jts" / "ibgateway" / "1053").mkdir(parents=True)
    (tmp_path / "Applications").mkdir()
    found = gw.find_installs(tmp_path, roots=())
    assert [p.name for p in found] == ["1053"] and gw.version_of(found) == "10.53"
    assert gw.running_process(["/Users/x/Jts/tws/1050/jars/x.jar"]) == "TWS"
    assert gw.running_process(["/Applications/Trader Workstation 10.50/Trader Workstation 10.50"
                               ".app/Contents/MacOS/JavaApplicationStub"]) == "TWS"  # fmt: skip
    assert gw.running_process(["sed -i s/java ibgateway.GWClient/x/ test.py"]) is None
    assert gw.running_process(["/usr/bin/python"]) is None


@pytest.mark.parametrize(("state", "error", "expected"), [
    (None, None, gw.NOT_CONNECTED_YET),
    (ProviderState.OK, None, gw.API_CONNECTED),
    (ProviderState.ERROR, "AuthenticationError: session not logged in", gw.SESSION_EXPIRED),
    (ProviderState.NO_PERMISSION, "PermissionDeniedError: TWS 354: not subscribed",
     gw.SUBSCRIPTION_REQUIRED),
    (ProviderState.NO_PERMISSION, "PermissionDeniedError: no access", gw.PERMISSION_BLOCKED),
    (ProviderState.RATE_LIMITED, "RateLimitedError: TWS 162 pacing", gw.PACING_LIMITED),
    (ProviderState.UNREACHABLE, "ProviderUnavailableError: TWS 326 client id already in use",
     gw.CLIENT_ID_IN_USE),
    (ProviderState.UNREACHABLE, "ProviderUnavailableError: 1100 connectivity lost",
     gw.API_DISCONNECTED),
])  # fmt: skip
def test_api_state_comes_from_real_call_outcomes(state: Any, error: Any, expected: str) -> None:
    t = HealthTracker("ibkr")
    t.state, t.last_error = state, error
    assert gw.api_state(t) == expected


def ib_source(clock: Clock, backend: FakeIbkrBackend) -> ibkr.IbkrProvider:
    async def no_wait(_s: float) -> None:
        return None

    return ibkr.IbkrProvider(Settings(_env_file=None), backend=backend, clock=clock,  # type: ignore[call-arg]
                             sleep=no_wait, reconnect_attempts=1)  # fmt: skip


def test_ibkr_joins_late_alongside_yahoo_and_its_failure_never_stops_yahoo() -> None:
    clock = Clock(datetime(2026, 12, 14, 15, 0, tzinfo=UTC))
    aapl = {"conid": 1, "currency": "USD", "exchange": "NASDAQ", "market": "US"}
    backend = FakeIbkrBackend(contracts={"AAPL": aapl})
    backend.snapshots = {
        1: {"last": "190.10", "ts": int(clock().timestamp() * 1000) - 1000, "md_type": 3}
    }  # md_type 3 = delayed (no real-time entitlement)
    source = ib_source(clock, backend)
    gateway_up = {"v": False}

    def probe() -> tuple[dict[str, Any], QuoteFeed | None]:
        if not gateway_up["v"]:
            return {"status": "BLOCKED_NETWORK", "detail": gw.NOT_RUNNING}, None
        return {"status": "CONFIGURED"}, QuoteFeed(source, [ref("AAPL", 1)],
                                                   snapshot_interval_s=0.05)  # fmt: skip

    hub = LiveDataHub(HubConfig(watchlist=[ref("AAPL", 1)], quote_interval_s=0.05),
                      quotes=FakeSource("yahoo_market", clock),  # type: ignore[arg-type]
                      late_feeds=[LateFeed("ibkr", probe, lambda s: {
                          "api_state": gw.api_state(s.health)}, interval_s=0.05)],
                      clock=clock)  # fmt: skip

    async def go() -> None:
        await hub.start()
        await until(
            lambda: hub.sources()["sources"].get("ibkr", {}).get("status") == "BLOCKED_NETWORK"
        )
        assert "ibkr" not in hub.engine.runners and hub.quotes()  # yahoo already collecting
        gateway_up["v"] = True  # gateway started after PQP
        await until(lambda: {q["source"] for q in hub.quotes()} >= {"ibkr", "yahoo_market"})
        st = hub.sources()["sources"]["ibkr"]
        assert st["api_state"] == gw.API_CONNECTED
        (ib_row,) = [q for q in hub.quotes() if q["source"] == "ibkr"]
        assert ib_row["feed"] == "DELAYED"  # never promoted to real time
        backend.fail_next = [ProviderUnavailableError("ibkr", "1100 connectivity lost")] * 50
        yahoo_calls = hub.engine.runners["yahoo_market"].config.source.calls  # type: ignore[attr-defined]
        await until(
            lambda: (
                hub.engine.runners["yahoo_market"].config.source.calls  # type: ignore[attr-defined]
                > yahoo_calls + 3
            )
        )  # yahoo keeps polling while ibkr fails
        await hub.stop()

    asyncio.run(go())


def test_composition_root_probes_the_gateway_and_requests_stocks_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = {"PQP_DATA_SOURCES": "ibkr"}
    s = Settings(_env_file=None, ib_port=4002)  # type: ignore[call-arg]
    monkeypatch.setattr(
        gw,
        "diagnose",
        lambda *a, **k: gw.GatewayProbe(
            gw.NOT_INSTALLED, "127.0.0.1", 4002, 1, detail="none", guide="g"
        ),
    )
    hub = ds.build_live_hub(s, env)
    # not usable until it joins, but its state is known from the first probe
    assert hub is not None and not hub.configured and hub.late_feeds[0].code == "ibkr"
    assert hub.sources()["sources"]["ibkr"]["gateway"]["state"] == gw.NOT_INSTALLED
    entry, feed = hub.late_feeds[0].probe()
    assert feed is None and entry["status"] == "BLOCKED_NETWORK"
    assert entry["gateway"]["state"] == gw.NOT_INSTALLED
    monkeypatch.setattr(
        gw, "diagnose", lambda *a, **k: gw.GatewayProbe(gw.REACHABLE, "127.0.0.1", 4002, 1)
    )
    entry, feed = hub.late_feeds[0].probe()
    assert entry["status"] == "CONFIGURED" and feed is not None
    assert (
        feed.source.code == "ibkr" and len(feed.symbols) == 26
    )  # 13 stocks + 13 ETFs (8 SPDR sectors, R10-3)
    assert all(r.attributes["sec_type"] == "STK" for r in feed.symbols)
    monkeypatch.setattr(
        gw,
        "diagnose",
        lambda *a, **k: gw.GatewayProbe(gw.LIVE_NOT_AUTHORISED, "127.0.0.1", 4001, 1),
    )
    assert hub.late_feeds[0].probe()[0]["status"] == "BLOCKED_PERMISSION"


def test_rockflow_is_reported_blocked_by_permission_and_never_built() -> None:
    hub = ds.build_live_hub(Settings(_env_file=None), {"PQP_DATA_SOURCES": "rockflow"})  # type: ignore[call-arg]
    assert hub is not None and not hub.configured
    assert hub.sources()["sources"]["rockflow"]["status"] == "BLOCKED_PERMISSION"


def test_a_reachable_gateway_without_usable_symbols_adds_no_runner() -> None:
    clock = Clock(datetime(2026, 12, 14, 15, 0, tzinfo=UTC))
    source = ib_source(clock, FakeIbkrBackend())
    hub = LiveDataHub(HubConfig(watchlist=[ref("AAPL", 1)], quote_interval_s=0.05),
                      quotes=FakeSource("yahoo_market", clock),  # type: ignore[arg-type]
                      late_feeds=[LateFeed("ibkr", lambda: ({"status": "CONFIGURED"},
                                                            QuoteFeed(source, [])),
                                           interval_s=0.05)],
                      clock=clock)  # fmt: skip

    async def go() -> None:
        await hub.start()
        await until(lambda: "ibkr" in hub.sources()["sources"])
        await asyncio.sleep(0.2)
        assert "ibkr" not in hub.engine.runners  # nothing to request: no runner, no calls
        await hub.stop()

    asyncio.run(go())
