"""FINRA short data, SEC latest filings and PR Newswire RSS on SYNTHETIC payloads (shapes
copied from the live responses checked 2026-12-20; values invented)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
import pytest

from pqp.core.errors import MissingCredentialsError
from pqp.market_data.news import feed_xml
from pqp.market_data.news.feed_xml import FeedFormatError
from pqp.market_data.news.models import AssociationBasis, NewsTimeBasis
from pqp.market_data.providers import finra_short, press_wire_rss, sec_latest
from pqp.market_data.providers.errors import DataFormatError

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

DAILY = (
    "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n"
    "20261218|AAA|1000.5|0|4000|Q\n"
    "20261218|ZZZ|250|10|1000.25|B,Q,N\n"
    "2\n"
)

SI = [
    {
        "settlementDate": "2026-11-30",
        "symbolCode": "ZZZ",
        "currentShortPositionQuantity": 1500,
        "previousShortPositionQuantity": 1000,
        "changePercent": 50.0,
        "averageDailyVolumeQuantity": 500,
        "daysToCoverQuantity": 3.0,
        "marketClassCode": "NNM",
    },
    {
        "settlementDate": "2026-11-13",
        "symbolCode": "ZZZ",
        "currentShortPositionQuantity": 1000,
        "previousShortPositionQuantity": None,
        "changePercent": None,
        "averageDailyVolumeQuantity": None,
        "daysToCoverQuantity": None,
        "marketClassCode": "NNM",
    },
]

SEC_FEED = """<?xml version="1.0" encoding="ISO-8859-1" ?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>Latest Filings</title>
<entry>
<title>8-K - EXAMPLE CORP (0000123456) (Filer)</title>
<link rel="alternate" type="text/html" href="https://www.sec.gov/Archives/x-index.htm"/>
<summary type="html"> &lt;b&gt;Filed:&lt;/b&gt; 2026-12-18 &lt;b&gt;AccNo:&lt;/b&gt; 1
&lt;br&gt;Item 1.01: Entry into a Material Definitive Agreement
&lt;br&gt;Item 9.01: Financial Statements and Exhibits</summary>
<updated>2026-12-18T17:29:59-05:00</updated>
<category scheme="https://www.sec.gov/" label="form type" term="8-K"/>
<id>urn:tag:sec.gov,2008:accession-number=0000000000-26-000001</id>
</entry>
<entry>
<title>8-K - OTHER INC (0000999999) (Filer)</title>
<updated>2026-12-18T17:00:00-05:00</updated>
<id>urn:tag:sec.gov,2008:accession-number=0000000000-26-000002</id>
</entry>
</feed>"""

PRN_FEED = """<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"
 xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><title>All News Releases</title>
<item><title>Example Corp Announces Results</title><link>https://www.prnewswire.com/a.html</link>
<guid>https://www.prnewswire.com/a.html</guid><pubDate>Sat, 19 Dec 2026 18:02:00 +0000</pubDate>
<description>&lt;p&gt;Example Corp (NASDAQ: EXMP) and partner
(NYSE: PRT) said &amp;amp; more&lt;/p&gt;</description>
<dc:contributor>Example Corp</dc:contributor></item>
<item><title>No ticker here</title><link>https://www.prnewswire.com/b.html</link>
<pubDate>not a date</pubDate></item>
</channel></rss>"""


def run(coro):  # one event loop per test (rate limiters are loop-bound)
    return asyncio.run(coro)


# ---- FINRA -----------------------------------------------------------------------------------


def test_daily_file_parsed_footer_skipped_ratio_exact() -> None:
    rows = finra_short.parse_daily(DAILY)
    assert [r.symbol for r in rows] == ["AAA", "ZZZ"]
    assert rows[1].day == date(2026, 12, 18)
    assert rows[1].short_ratio == Decimal("250") / Decimal("1000.25")
    assert finra_short.parse_daily(DAILY, {"ZZZ"})[0].symbol == "ZZZ"


def test_daily_file_bad_header_or_fields_refused() -> None:
    with pytest.raises(DataFormatError):
        finra_short.parse_daily("Symbol|Volume\nA|1\n")
    with pytest.raises(DataFormatError):
        finra_short.parse_daily(DAILY.replace("|Q\n", "\n", 1))


def test_short_interest_sorted_and_nulls_kept() -> None:
    rows = finra_short.parse_short_interest(SI)
    assert [r.settlement_date for r in rows] == [date(2026, 11, 13), date(2026, 11, 30)]
    assert rows[0].days_to_cover is None and rows[1].days_to_cover == 3.0
    with pytest.raises(DataFormatError):
        finra_short.parse_short_interest({"not": "a list"})


def test_provider_missing_day_is_none_and_history_skips_weekends() -> None:
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path.rsplit("/", 1)[-1])
        if req.url.path.endswith("CNMSshvol20261218.txt"):
            return httpx.Response(200, text=DAILY)
        if req.method == "POST":
            assert json.loads(req.content)["compareFilters"][0]["fieldValue"] == "ZZZ"
            return httpx.Response(200, json=SI)
        return httpx.Response(403, text="AccessDenied")

    async def scenario() -> None:
        p = finra_short.FinraShortProvider(transport=httpx.MockTransport(handler))
        assert await p.daily_short_volume(date(2026, 12, 17)) is None
        hist = await p.short_volume_history({"ZZZ"}, date(2026, 12, 20), sessions=1)
        assert [r.day for r in hist] == [date(2026, 12, 18)]
        si = await p.short_interest("zzz", date(2026, 11, 1), date(2026, 12, 20))
        assert si[-1].short_interest == 1500

    run(scenario())
    assert "CNMSshvol20261220.txt" not in seen and "CNMSshvol20261219.txt" not in seen


# ---- XML safety ------------------------------------------------------------------------------


def test_feed_with_doctype_or_entity_is_refused() -> None:
    bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    with pytest.raises(FeedFormatError):
        feed_xml.parse(bomb)
    with pytest.raises(DataFormatError):
        sec_latest.parse_feed(bomb, NOW)
    with pytest.raises(DataFormatError):
        press_wire_rss.parse_feed(bomb, NOW)


def test_dates_need_a_zone() -> None:
    assert feed_xml.iso("2026-12-18T17:29:59-05:00") == datetime(
        2026, 12, 18, 22, 29, 59, tzinfo=UTC
    )
    assert feed_xml.iso("2026-12-18T17:29:59") is None
    assert feed_xml.rfc822("Sat, 19 Dec 2026 18:02:00 +0000") == datetime(
        2026, 12, 19, 18, 2, tzinfo=UTC
    )
    assert feed_xml.rfc822("garbage") is None


# ---- SEC -------------------------------------------------------------------------------------


def test_sec_feed_items_split_and_ticker_only_from_the_map() -> None:
    arts = sec_latest.parse_feed(SEC_FEED, NOW, {"123456": "EXMP"})
    a, b = arts
    assert a.headline == (
        "8-K - EXAMPLE CORP: Item 1.01: Entry into a Material Definitive "
        "Agreement; Item 9.01: Financial Statements and Exhibits"
    )
    assert a.related_symbols == ("EXMP",)
    assert a.associations == {"EXMP": AssociationBasis.PROVIDER_TAGGED}
    assert a.published_at == datetime(2026, 12, 18, 22, 29, 59, tzinfo=UTC)
    assert a.time_basis is NewsTimeBasis.PROVIDER_AWARE and a.related_topics == ("FORM_8-K",)
    assert b.related_symbols == ()  # CIK not in the map: never guessed
    assert sec_latest.parse_feed(SEC_FEED, NOW, symbol="xyz")[1].related_symbols == ("XYZ",)


def test_sec_needs_user_agent_before_any_request() -> None:
    def handler(req: httpx.Request) -> httpx.Response:  # pragma: no cover - must not be called
        raise AssertionError("request sent without a User-Agent")

    p = sec_latest.SecLatestFilingsProvider(user_agent="", transport=httpx.MockTransport(handler))
    with pytest.raises(MissingCredentialsError):
        run(p.latest())
    assert run(p.verify()).status == "BLOCKED_CREDENTIALS"


def test_sec_company_request_uses_allowed_count() -> None:
    got: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        got.update(dict(req.url.params))
        got["ua"] = req.headers["user-agent"]
        return httpx.Response(200, text=SEC_FEED, headers={"content-type": "application/xml"})

    p = sec_latest.SecLatestFilingsProvider(
        user_agent="Test test@example.com",
        transport=httpx.MockTransport(handler),
        clock=lambda: NOW,
    )
    batch = run(p.fetch_news(["exmp"], 5))
    assert got["CIK"] == "EXMP" and got["count"] == "10" and got["ua"] == "Test test@example.com"
    assert all(a.related_symbols == ("EXMP",) for a in batch.articles)


# ---- PR Newswire -----------------------------------------------------------------------------


def test_prn_tickers_from_exchange_tags_only() -> None:
    arts = press_wire_rss.parse_feed(PRN_FEED, NOW)
    a, b = arts
    assert a.related_symbols == ("EXMP", "PRT")
    assert a.associations["EXMP"] is AssociationBasis.TEXT_MATCH
    assert a.summary is not None and "&" in a.summary and "<p>" not in a.summary
    assert a.related_companies == ("Example Corp",)
    assert b.related_symbols == () and b.published_at is None
    assert b.time_basis is NewsTimeBasis.MISSING
    assert press_wire_rss.tickers_in("Apple (NASDAQ: AAPL) vs ACME (OTC: X)") == ("AAPL",)


def test_prn_symbol_filter() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=PRN_FEED, headers={"content-type": "application/xml"})

    async def scenario() -> None:
        p = press_wire_rss.PrNewswireRssProvider(
            transport=httpx.MockTransport(handler), clock=lambda: NOW
        )
        hits = (await p.fetch_news(["prt"])).articles
        assert [a.headline for a in hits] == ["Example Corp Announces Results"]
        assert len((await p.fetch_news([])).articles) == 2

    run(scenario())
