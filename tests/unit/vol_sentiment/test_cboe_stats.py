"""Cboe volatility indices + daily put/call statistics (2026-12-19). Synthetic data shaped like
the responses observed on 2026-12-19; no network."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from pqp.market_data.providers import cboe_stats as cs
from pqp.market_data.providers.errors import DataFormatError, SymbolNotFoundError
from pqp.market_data.vol_sentiment import (
    TermState,
    fetch_stats,
    pc_history,
    reading,
    snapshot,
    term_structure,
)

NOW = datetime(2026, 12, 19, tzinfo=UTC)


def page(day: str, options: dict[str, Any] | None, chunks: int = 3) -> str:
    """A page whose embedded JSON is split over several self.__next_f.push chunks."""
    flight = (
        '25:["$","$L33",null,'
        + json.dumps(
            {
                "data": {
                    "optionsData": options,
                    "selectedDate": day,
                    "minDate": "2019-10-07",
                    "prevTradingDay": "2026-12-18",
                }
            },
            separators=(",", ":"),
        )
        + "]\n"
    )
    n = len(flight) // chunks + 1
    parts = [flight[i : i + n] for i in range(0, len(flight), n)]
    pushes = "".join(f"<script>self.__next_f.push([1,{json.dumps(p)}])</script>" for p in parts)
    return f"<html><body>{pushes}</body></html>"


def options(put: int = 50, call: int = 100) -> dict[str, Any]:
    def vol(c: int, p: int) -> list[dict[str, Any]]:
        return [
            {"name": "VOLUME", "call": c, "put": p, "total": c + p},
            {"name": "OPEN INTEREST", "call": c * 10, "put": p * 10, "total": (c + p) * 10},
        ]

    return {
        "ratios": [
            {"name": "TOTAL PUT/CALL RATIO", "value": "0.74"},
            {"name": "EQUITY PUT/CALL RATIO", "value": "0.52"},
        ],
        "SUM OF ALL PRODUCTS": vol(200, 150),
        "INDEX OPTIONS": vol(40, 50),
        "EQUITY OPTIONS": vol(call, put),
    }


def test_parse_daily_stats_across_chunks() -> None:
    s = cs.parse_daily_stats(page("2026-12-18", options()), NOW)
    assert s is not None and s.session_date == date(2026, 12, 18)
    assert s.ratio("equity put/call ratio") == Decimal("0.52")
    assert s.volume["EQUITY OPTIONS"].put_call == Decimal("0.5000")
    assert s.open_interest["INDEX OPTIONS"].put == 500


def test_non_trading_day_is_none_and_broken_page_fails_loudly() -> None:
    assert cs.parse_daily_stats(page("2026-12-19", None), NOW) is None
    with pytest.raises(DataFormatError):
        cs.parse_daily_stats("<html>redesigned</html>", NOW)
    with pytest.raises(DataFormatError):
        cs.parse_daily_stats(page("2026-12-18", {"ratios": []}), NOW)


def test_index_csv_ohlc_and_single_column() -> None:
    ohlc = cs.parse_index_csv(
        "VIX",
        "DATE,OPEN,HIGH,LOW,CLOSE\n12/17/2026,20,21,19,20.5\n12/18/2026,21.19,21.19,17.15,17.39\n",
    )
    assert ohlc[-1] == cs.IndexBar(
        "VIX",
        date(2026, 12, 18),
        Decimal("21.19"),
        Decimal("21.19"),
        Decimal("17.15"),
        Decimal("17.39"),
    )
    skew = cs.parse_index_csv("SKEW", "DATE,SKEW\n12/18/2026,147.39\n12/19/2026,\n")
    assert len(skew) == 1 and skew[0].open is None and skew[0].close == Decimal("147.39")
    with pytest.raises(DataFormatError):
        cs.parse_index_csv("VVIX", "DATE,FOO\n12/18/2026,1\n")


def test_provider_follows_redirect_and_maps_errors() -> None:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.url.host == "cdn.cboe.com":
            return httpx.Response(307, headers={"location": str(r.url).replace("cdn.", "cdn-api.")})
        if "daily_prices" in r.url.path:
            return httpx.Response(200, text="DATE,VVIX\n12/18/2026,87.58\n")
        return httpx.Response(404)

    async def scenario() -> None:  # one event loop: the shared rate limiter is loop-bound
        p = cs.CboeStatsProvider(transport=httpx.MockTransport(handler))
        bars = await p.index_history("vvix")
        assert bars[0].close == Decimal("87.58") and seen[1].url.host == "cdn-api.cboe.com"
        assert seen[0].headers["User-Agent"].startswith("PersonalQuantPlatform")
        with pytest.raises(SymbolNotFoundError):
            await p.index_history("SPX")
        with pytest.raises(SymbolNotFoundError):
            await p.daily_stats(date(2019, 1, 2))
        with pytest.raises(SymbolNotFoundError, match="404"):
            await p.daily_stats(date(2026, 12, 18))

    asyncio.run(scenario())


def test_fetch_stats_skips_weekends_and_holidays() -> None:
    asked: list[date] = []

    class Fake:
        async def daily_stats(self, d: date) -> Any:
            asked.append(d)
            return (
                None
                if d == date(2026, 12, 17)
                else cs.parse_daily_stats(page(d.isoformat(), options()), NOW)
            )

    stats = asyncio.run(fetch_stats(Fake(), date(2026, 12, 20), 6, pause_s=0))
    assert all(d.weekday() < 5 for d in asked)  # Sat/Sun never requested
    assert [s.session_date for s in stats] == [
        date(2026, 12, 14),
        date(2026, 12, 15),
        date(2026, 12, 16),
        date(2026, 12, 18),
    ]


def bar(name: str, d: date, close: str) -> cs.IndexBar:
    return cs.IndexBar(name, d, None, None, None, Decimal(close))


def test_term_structure_states() -> None:
    d1, d2, d3 = date(2026, 12, 16), date(2026, 12, 17), date(2026, 12, 18)
    ix = {
        "VIX": [bar("VIX", d1, "15"), bar("VIX", d2, "19"), bar("VIX", d3, "25")],
        "VIX3M": [bar("VIX3M", d1, "18"), bar("VIX3M", d2, "20"), bar("VIX3M", d3, "24")],
        "VIX9D": [bar("VIX9D", d3, "30")],
    }
    ts = term_structure(ix)
    assert [p.state for p in ts] == [
        TermState.STEEP_CONTANGO,
        TermState.CONTANGO,
        TermState.BACKWARDATION,
    ]
    assert ts[-1].vix9d_vix == Decimal("1.2000") and ts[0].vix9d_vix is None


def test_reading_percentile_and_insufficient_history() -> None:
    series = [(date(2026, 1, 1 + i), float(i)) for i in range(30)]
    r = reading("x", series)
    assert r.label == "HIGH" and r.percentile == 100.0 and r.window == 30
    low = reading("x", [*series, (date(2026, 2, 1), -5.0)])
    assert low.label == "LOW"
    assert reading("x", series[:5]).label == "INSUFFICIENT_HISTORY"


def test_snapshot_combines_indices_and_put_call() -> None:
    days = [date(2026, 11, 1 + i) for i in range(25)]
    stats = [
        cs.parse_daily_stats(page(d.isoformat(), options(put=40 + i)), NOW)
        for i, d in enumerate(days)
    ]
    ix = {
        "VIX": [bar("VIX", d, "16") for d in days],
        "VIX3M": [bar("VIX3M", d, "18") for d in days],
    }
    snap = snapshot(ix, stats)
    names = {r.name: r for r in snap["readings"]}
    assert snap["term_structure"].state is TermState.STEEP_CONTANGO
    assert names["EQUITY P/C"].label == "HIGH" and names["EQUITY P/C"].window == 25
    assert len(pc_history(stats, "INDEX OPTIONS")) == 25


def test_renamed_spx_section_maps_to_current_name() -> None:
    old = options()
    old["SPX + SPXW"] = old.pop("INDEX OPTIONS")
    old["ratios"].append({"name": "SPX + SPXW PUT/CALL RATIO", "value": "1.10"})
    s = cs.parse_daily_stats(page("2026-10-20", old), NOW)
    assert s is not None and "SPX + SPXW + SPXO" in s.volume
    assert s.ratio("SPX + SPXW PUT/CALL RATIO") == Decimal("1.10")
    assert s.ratios["SPX + SPXW + SPXO PUT/CALL RATIO"] == Decimal("1.10")


def test_snapshot_prefers_archived_put_call_series() -> None:
    days = [date(2026, 11, 1 + i) for i in range(25)]
    archive = {"EQUITY OPTIONS": [(d, 0.6 + i / 100) for i, d in enumerate(days)]}
    fetched = [cs.parse_daily_stats(page("2026-11-25", options()), NOW)]
    snap = snapshot({}, fetched, pc_series=archive)
    r = {x.name: x for x in snap["readings"]}
    assert r["EQUITY P/C"].window == 25 and r["EQUITY P/C"].label == "HIGH"
    assert r["INDEX P/C"].label == "INSUFFICIENT_HISTORY"  # no archive for it: fetched only
