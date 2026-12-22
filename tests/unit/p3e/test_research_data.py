"""Macro (FRED), SEC filings and company financials (FMP) through the live hub (2026-12-12).

The REAL adapters run against httpx.MockTransport (SYNTHETIC payloads shaped like the
documented responses), so parsing, the hub views, the service statuses and the composition
root are exercised together. No network; nothing here is a live verification."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.market_data.live import Company, HubConfig, LiveDataHub, MacroSeries
from pqp.market_data.providers.fmp import FmpProvider
from pqp.market_data.providers.fred import FredProvider
from pqp.market_data.providers.sec_edgar import SecEdgarProvider
from pqp.runtime import data_sources as ds
from pqp.services.live import LiveDataService
from pqp.services.result import ContractStatus

NOW = datetime(2026, 12, 12, 16, 0, tzinfo=UTC)


def clock() -> datetime:
    return NOW


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def fred_handler(req: httpx.Request) -> httpx.Response:
    sid = req.url.params["series_id"]
    if sid == "BROKEN":
        return httpx.Response(500, json={"error_message": "server error"})
    obs = [{"date": "2026-09-01", "realtime_start": "2026-10-15", "realtime_end": "9999-12-31",
            "value": "3.10"},
           {"date": "2026-10-01", "realtime_start": "2026-11-13", "realtime_end": "9999-12-31",
            "value": "."}]  # fmt: skip
    return httpx.Response(200, json={"count": 2, "observations": obs})


def sec_handler(req: httpx.Request) -> httpx.Response:
    assert req.headers["User-Agent"] == "Test Person test@example.com"
    recent = {"accessionNumber": ["0001045810-26-000101", "0001045810-26-000090"],
              "filingDate": ["2026-11-19", "2026-08-27"],
              "reportDate": ["2026-10-26", ""],
              "acceptanceDateTime": ["2026-11-19T16:21:05.000Z", "2026-08-27T16:05:00.000Z"],
              "form": ["10-Q", "8-K"], "primaryDocument": ["nvda-20261026.htm", "x8k.htm"],
              "items": ["", "2.02,9.01"]}  # fmt: skip
    return httpx.Response(
        200,
        json={
            "cik": "1045810",
            "name": "NVIDIA CORP",
            "tickers": ["NVDA"],
            "filings": {"recent": recent},
        },
    )


def fmp_handler(req: httpx.Request) -> httpx.Response:
    if req.url.path.endswith("/profile"):
        return httpx.Response(
            200,
            json=[
                {
                    "symbol": "NVDA",
                    "companyName": "NVIDIA",
                    "currency": "USD",
                    "sector": "Technology",
                }
            ],
        )
    return httpx.Response(
        200,
        json=[
            {
                "date": "2026-01-25",
                "symbol": "NVDA",
                "period": "FY",
                "fiscalYear": "2026",
                "reportedCurrency": "USD",
                "filingDate": "2026-02-26",
                "acceptedDate": "2026-02-26 16:30:00",
                "revenue": 130497000000,
                "netIncome": 72880000000,
            }
        ],
    )


def hub() -> LiveDataHub:
    fred = FredProvider(settings(fred_api_key=SecretStr("SYNTHETIC-KEY")),
                        transport=httpx.MockTransport(fred_handler), clock=clock)  # fmt: skip
    sec = SecEdgarProvider(settings(sec_user_agent="Test Person test@example.com"),
                           transport=httpx.MockTransport(sec_handler), clock=clock)  # fmt: skip
    fmp = FmpProvider(settings(fmp_api_key=SecretStr("SYNTHETIC-KEY")),
                      transport=httpx.MockTransport(fmp_handler), clock=clock)  # fmt: skip
    cfg = HubConfig(watchlist=[],
                    macro_series=[MacroSeries("UNRATE", "unemployment_rate", "M", "Percent", "SA",
                                              "documentation"),
                                  MacroSeries("BROKEN", "broken", "M", "x", "", "documentation")],
                    research_companies=[Company("NVDA", "0001045810", "UNVERIFIED", True),
                                        Company("SPYX", None, "NONE", False)])  # fmt: skip
    return LiveDataHub(cfg, macro=fred, filings=sec, financials=fmp, clock=clock)


def test_macro_keeps_observation_vintage_and_missing_values_and_isolates_a_bad_series() -> None:
    h = hub()
    asyncio.run(h.refresh_macro())
    unrate, broken = h.macro()["series"]
    assert unrate["latest"] == {"date": "2026-09-01", "value": 3.1, "vintage_date": "2026-10-15",
                                "published_at": unrate["latest"]["published_at"],
                                "knowledge_time": unrate["latest"]["knowledge_time"]}  # fmt: skip
    assert unrate["observations"][-1]["value"] is None  # FRED '.' stays missing, never 0
    assert broken["latest"] is None and "BROKEN" in h.errors["macro:series"]
    res = LiveDataService(h, clock).macro()
    assert res.status is ContractStatus.PARTIAL and "LATEST_VINTAGE_ONLY" in res.flags


def test_filings_are_newest_first_with_conservative_publication_time_and_links() -> None:
    h = hub()
    asyncio.run(h.refresh_filings())
    v = h.filings("NVDA")
    q10, k8 = v["filings"]
    assert q10["form"] == "10-Q" and q10["period_of_report"] == "2026-10-26"
    # EDGAR's 'Z' may be US Eastern wall time: the LATER reading is used (never earlier)
    assert q10["published_at"] == "2026-11-19T21:21:05+00:00"
    assert q10["url"] == ("https://www.sec.gov/Archives/edgar/data/1045810/"
                          "000104581026000101/nvda-20261026.htm")  # fmt: skip
    assert k8["items"] == "2.02,9.01" and q10["cik_verification"] == "UNVERIFIED"
    assert "SPYX" not in v["companies"]  # no CIK -> not requested
    res = LiveDataService(h, clock).filings("NVDA")
    assert res.status is ContractStatus.PARTIAL and "CIK_FROM_SEED_FILE" in res.flags


def test_financials_are_as_reported_with_the_vendor_zone_left_unconverted() -> None:
    h = hub()
    asyncio.run(h.refresh_financials())
    v = h.financials("NVDA")
    assert v is not None and v["profile"]["name"] == "NVIDIA"
    (fy,) = v["statements"]["income"]
    assert fy["values"]["revenue"] == 130497000000 and fy["period_end"] == "2026-01-25"
    assert fy["accepted_at_as_delivered"] == "2026-02-26 16:30:00"
    assert "ZONE_UNSPECIFIED" in fy["flags"]
    assert h.financials("SPYX") is None  # no financial statements -> not requested
    res = LiveDataService(h, clock).financials("NVDA")
    assert res.status is ContractStatus.PARTIAL and "AS_REPORTED_BY_VENDOR" in res.flags


def test_unconfigured_research_sources_say_so_and_never_return_values() -> None:
    bare = LiveDataHub(HubConfig(watchlist=[]), clock=clock)
    svc = LiveDataService(bare, clock)
    for res in (svc.macro(), svc.filings(None), svc.financials("NVDA")):
        assert res.status is ContractStatus.INSUFFICIENT_DATA
        assert res.flags == ("NO_DATA_SOURCE_CONFIGURED",)
        assert res.value is None  # an empty object would be rendered as (empty) data
    # configured hub, but the research providers are blocked (no key): same answer
    blocked = ds.build_live_hub(settings(fred_api_key=SecretStr(""), fmp_api_key=SecretStr("")),
                                {"PQP_DATA_SOURCES": "kalshi,fred,fmp,sec_edgar"})  # fmt: skip
    assert blocked is not None and blocked.configured
    for res in (LiveDataService(blocked, clock).macro(), LiveDataService(blocked, clock).filings(
            None), LiveDataService(blocked, clock).financials("NVDA")):  # fmt: skip
        assert res.flags == ("NO_DATA_SOURCE_CONFIGURED",) and res.value is None
    assert LiveDataService(None, clock).macro().value is None


def test_composition_root_builds_keyed_research_adapters_only_with_credentials() -> None:
    env = {"PQP_DATA_SOURCES": "fred,sec_edgar,fmp"}
    blocked = ds.build_live_hub(settings(fred_api_key=SecretStr(""), fmp_api_key=SecretStr("")),
                                env)  # fmt: skip
    assert blocked is not None and not blocked.configured
    st = blocked.sources()["sources"]
    assert {st[n]["status"] for n in ("fred", "sec_edgar", "fmp")} == {"BLOCKED_CREDENTIALS"}
    keyed = settings(fred_api_key=SecretStr("SYNTHETIC-KEY"), fmp_api_key=SecretStr("SYNTHETIC"),
                     sec_user_agent="Test Person test@example.com")  # fmt: skip
    h = ds.build_live_hub(keyed, env)
    assert h is not None and h.macro_source is not None and h.filings_source is not None
    assert h.financials_source is not None
    # 15 P2 series + 5 R9 series (VIXCLS, DTWEXBGS, BAMLH0A0HYM2, WALCL, M2SL)
    assert len(h.config.macro_series) == 20 and any(c.cik for c in h.config.research_companies)
    assert all(c.symbol != "SPY" for c in h.config.research_companies)  # stocks only


def test_news_chain_defaults_to_official_sources_and_rejects_unknown_names() -> None:
    assert ds.news_chain({}, {"yahoo_news", "fmp_news", "alphavantage_news"}) == (
        "alphavantage_news",
        "fmp_news",
    )
    assert ds.news_chain({"PQP_NEWS_CHAIN": "fmp_news,yahoo_news"}, {"fmp_news", "yahoo_news"}) == (
        "fmp_news",
        "yahoo_news",
    )
    try:
        ds.news_chain({"PQP_NEWS_CHAIN": "kalshi"}, set())
    except Exception as exc:
        assert "not news providers" in str(exc)
    else:
        raise AssertionError("an unknown news provider must be refused")


def test_data_quality_counts_what_was_collected_and_shows_failover_events() -> None:
    from pqp.market_data.news.collector import NewsCollector
    from pqp.market_data.news.store import InMemoryNewsStore
    from pqp.market_data.providers.errors import RateLimitedError
    from tests.unit.p3e.test_news_failover import Scripted

    primary = Scripted("primary", [RateLimitedError("primary", "quota")])
    news = NewsCollector([primary, Scripted("secondary")], InMemoryNewsStore(),  # type: ignore[list-item]
                         lambda: ["NVDA"], clock=clock, chain=["primary", "secondary"])  # fmt: skip
    h = LiveDataHub(HubConfig(watchlist=[]), news=news, clock=clock)
    empty = LiveDataService(h, clock).data_quality()
    assert empty.status is ContractStatus.INSUFFICIENT_DATA and "NO_DATA_YET" in empty.flags
    asyncio.run(news.collect())
    v = h.data_quality()
    assert v["news"]["stories"] == 1 and v["news"]["by_quality"] == {"VALID": 1}
    assert v["quotes"]["total"] == 0 and v["bars"]["series"] == 0
    assert [e["kind"] for e in v["news_failover_events"]] == ["FAILOVER"]
    res = LiveDataService(h, clock).data_quality()
    assert res.status is ContractStatus.PARTIAL and "THIS_PROCESS_ONLY" in res.flags
