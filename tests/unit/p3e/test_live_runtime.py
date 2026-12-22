"""Phase 3D-R1 runtime wiring (2026-12-12): explicit opt-in of REAL providers only, credential
gating without any request, the LiveDataHub on the existing scheduler, the service layer's
labels, the API without a source. Fakes are injected only HERE (tests), never via the runtime."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.core.errors import ConfigurationError
from pqp.market_data.live import HubConfig, LiveDataHub
from pqp.market_data.news.collector import NewsCollector
from pqp.market_data.news.store import InMemoryNewsStore
from pqp.runtime import data_sources as ds
from pqp.services.live import LiveDataService
from pqp.services.result import ContractStatus, Trust
from tests.fakes.streams import Clock, FakeSource
from tests.phase10.test_health_security_logging import API, _client
from tests.unit.p3d.helpers import ref, until
from tests.unit.p3e.test_news import Ticker, yahoo_item
from tests.unit.phase9.conftest import login


def empty_settings() -> Settings:
    return Settings(_env_file=None, fmp_api_key=SecretStr(""), fred_api_key=SecretStr(""),
                    alphavantage_api_key=SecretStr(""), sec_user_agent="",
                    longport_app_key=SecretStr(""), longport_app_secret=SecretStr(""),
                    longport_access_token=SecretStr(""))  # type: ignore[call-arg]  # fmt: skip


def test_no_configuration_means_no_live_data() -> None:
    assert ds.build_live_hub(empty_settings(), {}) is None
    assert ds.build_live_hub(empty_settings(), {"PQP_DATA_SOURCES": " "}) is None


@pytest.mark.parametrize("name", ["fake", "synthetic", "test_provider", "yahoo,mock"])
def test_only_whitelisted_real_providers_can_be_configured(name: str) -> None:
    with pytest.raises(ConfigurationError, match="unknown provider"):
        ds.build_live_hub(empty_settings(), {"PQP_DATA_SOURCES": name})


def test_keyed_providers_without_keys_are_blocked_and_not_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pqp.runtime import ibgateway as gw

    monkeypatch.setattr(
        gw,
        "diagnose",
        lambda *a, **k: gw.GatewayProbe(gw.NOT_INSTALLED, "127.0.0.1", 4002, 1, detail="none"),
    )  # this Mac's real state
    names = "fred,fmp,fmp_news,alphavantage_news,longbridge,sec_edgar,ibkr,rockflow"
    hub = ds.build_live_hub(empty_settings(), {"PQP_DATA_SOURCES": names})
    assert hub is not None and not hub.configured  # nothing built -> no request ever sent
    st = {k: v["status"] for k, v in hub.sources()["sources"].items()}
    assert st.pop("ibkr") == "BLOCKED_NETWORK"
    assert st.pop("rockflow") == "BLOCKED_PERMISSION"  # token cannot be limited to data
    assert all(v == "BLOCKED_CREDENTIALS" for v in st.values())
    svc = LiveDataService(hub, lambda: datetime.now(UTC))
    assert svc.quotes().flags == ("NO_DATA_SOURCE_CONFIGURED",)


def test_seed_watchlist_states_its_basis() -> None:
    refs, names = ds.seed_watchlist()
    assert len(refs) == 33 and all(r.vendor_symbol in names for r in refs)


class FakeOptions:
    code = "fake_options"

    async def get_option_chain(self, symbol: str, expiry: str | None = None) -> Any:
        from pqp.market_data.providers.yahoo import OptionChain

        return OptionChain(symbol, datetime(2026, 12, 19, tzinfo=UTC).date(), datetime.now(UTC), ())


class FakeKalshi:
    code = "fake_kalshi"

    async def markets(self, *, status: str = "open", limit: int = 100) -> Any:
        return [], None


def test_hub_runs_everything_on_the_existing_scheduler_and_stops_cleanly() -> None:
    clock = Clock()
    src = FakeSource("fake_quotes", clock)
    from pqp.market_data.providers.news_yahoo import YahooNewsProvider

    news = NewsCollector([YahooNewsProvider(ticker_factory=lambda s: Ticker([yahoo_item(s)]),
                                            clock=clock)],
                         InMemoryNewsStore(), lambda: ["SPY"], clock=clock)  # fmt: skip
    hub = LiveDataHub(HubConfig(watchlist=[ref("AAPL", 1)], option_symbols=["SPY"],
                                quote_interval_s=0.05),
                      quotes=src, bars=src, news=news, options=FakeOptions(), kalshi=FakeKalshi(),
                      clock=clock)  # type: ignore[arg-type]  # fmt: skip

    async def go() -> None:
        await hub.start()
        assert {"hub:bars", "hub:news", "hub:options", "hub:kalshi", "hub:watchdog"} <= set(
            hub.engine.scheduler.jobs
        )
        await until(lambda: hub.quotes() and hub.bars_cache and len(hub.news_store) == 1
                    and "SPY" in hub.options_cache, timeout=5)  # fmt: skip
        await hub.stop()

    asyncio.run(go())
    assert not hub.engine.scheduler.running and not any(
        n.startswith("hub:") for n in hub.engine.scheduler.jobs
    )
    svc = LiveDataService(hub, clock)
    q = svc.quotes()
    assert q.status is ContractStatus.PARTIAL and q.trust is Trust.UNVERIFIED
    assert {"REAL_PROVIDER_DATA", "NOT_PERSISTED"} <= set(q.flags)
    n = svc.news(None, None, 10)
    assert n.value and n.value[0]["published_at"] and n.value[0]["fetched_at"]
    assert n.value[0]["sentiment_label"] == "NOT_AVAILABLE"
    assert hub.monitor.snapshot()["durability"] == "IN_MEMORY_NOT_RECOVERABLE"


def test_live_endpoints_without_a_source_say_insufficient_data() -> None:
    c = _client()
    assert c.get(f"{API}/news").status_code == 401
    login(c)
    for path in ("/data-sources", "/live/quotes", "/live/bars/AAPL", "/news", "/options/SPY",
                 "/prediction-markets"):  # fmt: skip
        body = c.get(f"{API}{path}").json()
        assert body["meta"]["status"] == "INSUFFICIENT_DATA", path
        assert "NO_DATA_SOURCE_CONFIGURED" in body["meta"]["flags"], path
    assert c.get(f"{API}/live/bars/..%2Fetc").status_code in (404, 422)


def test_configured_but_nothing_collected_yet_is_insufficient_data() -> None:
    """Quotes configured, nothing collected -> NO_DATA_YET. No NEWS provider configured -> the
    news view says NO_DATA_SOURCE_CONFIGURED (2026-12-12 directive 6.7), not NO_DATA_YET."""
    hub = LiveDataHub(HubConfig(watchlist=[ref("AAPL", 1)]), quotes=FakeSource("q", Clock()),
                      clock=Clock())  # type: ignore[arg-type]  # fmt: skip
    quotes = LiveDataService(hub, Clock()).quotes()
    assert quotes.status is ContractStatus.INSUFFICIENT_DATA
    assert "NO_DATA_YET" in quotes.flags and "NO_DATA_SOURCE_CONFIGURED" not in quotes.flags
    news = LiveDataService(hub, Clock()).news(None, None, 5)
    assert news.status is ContractStatus.INSUFFICIENT_DATA
    assert news.flags == ("NO_DATA_SOURCE_CONFIGURED",)


def test_one_news_provider_not_yet_run_is_single_provider_mode_without_data() -> None:
    collector = NewsCollector([object.__new__(type("P", (), {"code": "yahoo_news"}))],
                              InMemoryNewsStore(), lambda: ["AAPL"])  # type: ignore[list-item]  # fmt: skip
    hub = LiveDataHub(HubConfig(watchlist=[]), news=collector, clock=Clock())
    res = LiveDataService(hub, Clock()).news(None, None, 5)
    assert res.status is ContractStatus.INSUFFICIENT_DATA
    assert {"NO_DATA_YET", "SINGLE_PROVIDER_MODE"} <= set(res.flags)


def test_a_streaming_quote_feed_runs_beside_the_snapshot_source_and_reports_connection() -> None:
    """Longbridge-shaped second feed: its own symbols, its push stream's connection events reach
    the health book, its quotes appear next to the primary source's (SYNTHETIC fakes)."""
    from pqp.market_data.live import QuoteFeed
    from tests.fakes.streams import FakeStream

    clock = Clock()
    lb_source, lb_stream = FakeSource("longbridge", clock), FakeStream("longbridge", clock)
    hub = LiveDataHub(HubConfig(watchlist=[ref("AAPL", 1)], quote_interval_s=0.05),
                      quotes=FakeSource("yahoo_market", clock),  # type: ignore[arg-type]
                      quote_feeds=[QuoteFeed(lb_source, [ref("AAPL.US", 1)],  # type: ignore[arg-type]
                                             stream=lb_stream, snapshot_interval_s=0.05)],
                      clock=clock)  # fmt: skip

    async def go() -> None:
        await hub.start()
        await until(lambda: lb_stream.connects >= 1 and lb_stream._queue is not None)
        lb_stream.push(1, "190.25")
        await until(lambda: {q["source"] for q in hub.quotes()} >= {"yahoo_market", "longbridge"})
        assert lb_stream.subscribe_calls and lb_stream.subscribe_calls[0] == ("AAPL.US",)
        assert any(p == "longbridge" for p, _ in hub.health._last_seq)  # CONNECTED published
        await hub.stop()

    asyncio.run(go())
    assert hub.configured and "runner:longbridge" in hub.watchdog.beats


def test_longbridge_is_built_as_a_feed_only_with_all_three_credentials() -> None:
    keys = {"longport_app_key": SecretStr("SYNTHETIC-A"), "longport_app_secret": SecretStr("S"),
            "longport_access_token": SecretStr("T")}  # fmt: skip
    env = {"PQP_DATA_SOURCES": "longbridge"}
    partial = ds.build_live_hub(Settings(_env_file=None, longport_app_key=SecretStr("x")), env)  # type: ignore[call-arg]
    assert partial is not None and partial.quote_feeds == ()
    assert partial.sources()["sources"]["longbridge"]["status"] == "BLOCKED_CREDENTIALS"
    hub = ds.build_live_hub(Settings(_env_file=None, **keys), env)  # type: ignore[arg-type]
    assert hub is not None and len(hub.quote_feeds) == 1
    (feed,) = hub.quote_feeds
    assert feed.source.code == "longbridge" and feed.stream is feed.source
    assert all(s.vendor_symbol.endswith(".US") for s in feed.symbols) and len(feed.symbols) >= 18


def test_cboe_and_orats_adapters_resolve_by_name() -> None:
    """Regression guard: ADAPTERS must carry an entry for every SUPPORTED name the options
    engine looks up by name, so `_adapter("cboe")` / `_adapter("orats")` never KeyError."""
    assert ds._adapter("cboe").code == "cboe"
    assert ds._adapter("orats").code == "orats"


def test_cboe_needs_no_credential_and_orats_stays_blocked_without_a_token() -> None:
    """Cboe's free delayed feed is built without any key; its verify() is a real network call,
    so build_live_hub / options_engine must never invoke it (no await inside these sync
    functions) - only a static CONFIGURED_NOT_VERIFIED status is reported here."""
    hub = ds.build_live_hub(empty_settings(), {"PQP_DATA_SOURCES": "yahoo,cboe,orats"})
    assert hub is not None
    sources = hub.sources()["sources"]
    assert sources["cboe"]["status"] == "CONFIGURED_NOT_VERIFIED"
    detail = sources["options_intel"]["detail"]
    assert "cboe=CONFIGURED_NOT_VERIFIED" in detail
    assert "orats=BLOCKED_CREDENTIALS" in detail  # no ORATS_TOKEN -> never built, never requested
