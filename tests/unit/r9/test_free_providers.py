"""R9 free providers (2026-12-19): parsing of documented / observed response shapes, error mapping,
secrets kept out of URLs and envelopes, and BLOCKED_CREDENTIALS without a key. TEST DATA ONLY
(httpx.MockTransport) - no network."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.news.models import NewsTimeBasis
from pqp.market_data.providers import (
    bls,
    cftc,
    ecb,
    gdelt,
    massive,
    tiingo,
    treasury_fiscal,
    worldbank,
)
from pqp.market_data.providers.errors import (
    DataFormatError,
    PermissionDeniedError,
    RateLimitedError,
)

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)
SECRET = "zz-test-secret-value-0001"


def settings(**kw: Any) -> Settings:
    return Settings(_env_file=None, **kw)  # type: ignore[arg-type]


def transport(body: Any, status: int = 200, seen: list[httpx.Request] | None = None
              ) -> httpx.MockTransport:  # fmt: skip
    def handler(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(req)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handler)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_treasury_values_are_strings_and_null_is_none() -> None:
    body = {
        "data": [
            {
                "record_date": "2026-12-17",
                "tot_pub_debt_out_amt": "38000000000000.12",
                "debt_held_public_amt": "null",
            }
        ],
        "meta": {"count": 1},
        "links": {},
    }
    seen: list[httpx.Request] = []
    p = treasury_fiscal.TreasuryFiscalProvider(transport=transport(body, seen=seen))
    rows = run(p.debt_to_penny(date(2026, 12, 1)))
    assert rows[0].record_date == date(2026, 12, 17)
    assert rows[0].values["tot_pub_debt_out_amt"] == Decimal("38000000000000.12")
    assert rows[0].values["debt_held_public_amt"] is None
    assert "record_date%3Agte%3A2026-12-01" in str(
        seen[0].url
    ) or "record_date:gte:2026-12-01" in str(seen[0].url)
    with pytest.raises(DataFormatError):
        treasury_fiscal.parse({"data": [{"x": 1}]}, "d", NOW)
    with pytest.raises(DataFormatError):
        treasury_fiscal.parse([], "d", NOW)


def test_cftc_report_date_is_position_date_not_publication() -> None:
    body = [
        {
            "report_date_as_yyyy_mm_dd": "2026-12-16T00:00:00.000",
            "market_and_exchange_names": "E-MINI S&P 500 - CHICAGO MERCANTILE EXCHANGE",
            "cftc_contract_market_code": "13874A",
            "open_interest_all": "2000000",
            "noncomm_positions_long_all": "300000",
            "noncomm_positions_short_all": "",
        }
    ]
    rows = run(cftc.CftcCotProvider(transport=transport(body)).legacy_futures(("13874A",)))
    r = rows[0]
    assert r.report_date == date(2026, 12, 16)
    assert "PUBLICATION_TIME_UNKNOWN" in r.flags
    assert r.values["open_interest_all"] == Decimal("2000000")
    assert r.values["noncomm_positions_short_all"] is None
    with pytest.raises(DataFormatError):
        cftc.parse({"not": "a list"}, NOW)


def test_worldbank_rows_and_error_message() -> None:
    body = [
        {"page": 1, "pages": 1, "per_page": 200, "total": 2},
        [
            {
                "indicator": {"id": "FP.CPI.TOTL.ZG"},
                "country": {"id": "US"},
                "countryiso3code": "USA",
                "date": "2025",
                "value": 2.9,
            },
            {
                "indicator": {"id": "FP.CPI.TOTL.ZG"},
                "country": {"id": "US"},
                "countryiso3code": "USA",
                "date": "2024",
                "value": None,
            },
        ],
    ]
    rows = run(
        worldbank.WorldBankProvider(transport=transport(body)).indicator(
            "USA", "FP.CPI.TOTL.ZG", 2024, 2025
        )
    )
    assert [(r.period, r.value) for r in rows] == [("2025", Decimal("2.9")), ("2024", None)]
    with pytest.raises(DataFormatError, match="Invalid value"):
        worldbank.parse([{"message": [{"id": "120", "value": "Invalid value"}]}], NOW)


def test_ecb_sdmx_json_observations_sorted() -> None:
    body = {
        "dataSets": [
            {"series": {"0:0:0:0:0": {"observations": {"1": [1.17], "0": [1.16], "2": [None]}}}}
        ],
        "structure": {
            "dimensions": {
                "observation": [
                    {
                        "id": "TIME_PERIOD",
                        "values": [
                            {"id": "2026-12-16"},
                            {"id": "2026-12-17"},
                            {"id": "2026-12-18"},
                        ],
                    }
                ]
            }
        },
    }
    obs = run(
        ecb.EcbProvider(transport=transport(body)).series("EXR", "D.USD.EUR.SP00.A", "2026-12-01")
    )
    assert [(o.period, o.value) for o in obs] == [
        ("2026-12-16", Decimal("1.16")),
        ("2026-12-17", Decimal("1.17")),
        ("2026-12-18", None),
    ]
    with pytest.raises(DataFormatError):
        ecb.parse({"dataSets": []}, "EXR", "k", NOW)


def test_gdelt_seen_date_is_never_publication_time() -> None:
    body = {
        "articles": [
            {
                "url": "https://example.test/a",
                "title": "ZZTEST headline",
                "seendate": "20261219T101500Z",
                "domain": "example.test",
                "language": "English",
                "sourcecountry": "United States",
            },
            {"url": "", "title": "dropped: no url"},
        ]
    }
    p = gdelt.GdeltNewsProvider(lambda: {"ZZT": "ZZTEST Corp"}, transport=transport(body),
                                clock=lambda: NOW)  # fmt: skip
    batch = run(p.fetch_news(["ZZT"], 10))
    (a,) = batch.articles
    assert a.published_at is None and a.time_basis is NewsTimeBasis.MISSING
    assert a.raw_metadata["seen_at"] == "2026-12-19T10:15:00+00:00"
    assert run(p.fetch_news(["UNKNOWN"], 10)).articles == ()  # no name -> no query


def test_gdelt_429_is_rate_limited() -> None:
    p = gdelt.GdeltNewsProvider(transport=transport({"x": 1}, 429), clock=lambda: NOW)
    p._http._retry = None  # no sleeping in unit tests
    h = run(p.verify())
    assert h.status == "ERROR" and "RateLimited" in (h.detail or "")


def test_bls_failed_status_is_never_data() -> None:
    ok = {
        "status": "REQUEST_SUCCEEDED",
        "message": [],
        "Results": {
            "series": [
                {
                    "seriesID": "CUUR0000SA0",
                    "data": [
                        {
                            "year": "2026",
                            "period": "M11",
                            "periodName": "November",
                            "value": "330.1",
                            "latest": "true",
                            "footnotes": [{}],
                        },
                        {
                            "year": "2026",
                            "period": "M10",
                            "value": "-",
                            "footnotes": [{"text": "x"}],
                        },
                    ],
                }
            ]
        },
    }
    rows = bls.parse(ok, NOW)
    assert rows[0].value == Decimal("330.1") and rows[0].latest
    assert rows[1].value is None and rows[1].footnotes == ("x",)
    with pytest.raises(RateLimitedError):
        bls.parse(
            {
                "status": "REQUEST_NOT_PROCESSED",
                "message": ["daily threshold for total number of requests reached"],
            },
            NOW,
        )
    with pytest.raises(DataFormatError):
        bls.parse({"status": "REQUEST_FAILED", "message": ["Series does not exist"]}, NOW)


def test_bls_v2_key_stays_out_of_the_envelope() -> None:
    seen: list[httpx.Request] = []
    ok = {"status": "REQUEST_SUCCEEDED", "Results": {"series": []}}
    p = bls.BlsProvider(settings(bls_api_key=SecretStr(SECRET)), transport=transport(ok, seen=seen))
    assert run(p.series(["CUUR0000SA0"], 2025, 2026)) == []
    assert json.loads(seen[0].content)["registrationkey"] == SECRET  # sent in the body only
    assert SECRET not in str(seen[0].url)
    v1: list[httpx.Request] = []
    run(
        bls.BlsProvider(settings(bls_api_key=None), transport=transport(ok, seen=v1)).series(
            ["CUUR0000SA0"], 2025, 2026
        )
    )
    assert "/v1/" in str(v1[0].url)


@pytest.mark.parametrize(
    "mod, cls, var",
    [(tiingo, "TiingoProvider", "TIINGO_API_KEY"), (massive, "MassiveProvider", "MASSIVE_API_KEY")],
)
def test_keyed_providers_blocked_without_key(mod: Any, cls: str, var: str) -> None:
    calls: list[httpx.Request] = []
    p = getattr(mod, cls)(settings(tiingo_api_key=None, massive_api_key=None),
                          transport=transport([], seen=calls))  # fmt: skip
    method = p.eod if mod is tiingo else p.daily
    with pytest.raises(MissingCredentialsError, match=var):
        run(method("AAPL", date(2026, 12, 1), date(2026, 12, 18)))
    assert calls == []  # nothing sent


def test_tiingo_and_massive_keys_only_in_headers() -> None:
    seen: list[httpx.Request] = []
    t = tiingo.TiingoProvider(
        settings(tiingo_api_key=SecretStr(SECRET)),
        transport=transport(
            [
                {
                    "date": "2026-12-18T00:00:00.000Z",
                    "close": 10.5,
                    "adjClose": 10.4,
                    "splitFactor": 1.0,
                }
            ],
            seen=seen,
        ),
    )
    (bar,) = run(t.eod("ZZT", date(2026, 12, 1), date(2026, 12, 18)))
    assert bar.close == Decimal("10.5") and bar.session_date == date(2026, 12, 18)
    assert SECRET not in str(seen[0].url) and seen[0].headers["Authorization"] == f"Token {SECRET}"
    seen.clear()
    m = massive.MassiveProvider(
        settings(massive_api_key=SecretStr(SECRET)),
        transport=transport(
            {
                "status": "OK",
                "results": [
                    {
                        "t": 1797638400000,
                        "o": 1,
                        "h": 2,
                        "l": 0.5,
                        "c": 1.5,
                        "v": 100,
                        "vw": 1.2,
                        "n": 7,
                    }
                ],
            },
            seen=seen,
        ),
    )
    (agg,) = run(m.daily("ZZT", date(2026, 12, 1), date(2026, 12, 18)))
    assert agg.start.tzinfo is UTC and agg.close == Decimal("1.5") and agg.trades == 7
    assert SECRET not in str(seen[0].url) and seen[0].headers["Authorization"] == f"Bearer {SECRET}"
    with pytest.raises(PermissionDeniedError):
        massive.parse_aggs("ZZT", {"status": "NOT_AUTHORIZED", "message": "plan"}, NOW)
    with pytest.raises(DataFormatError):
        massive.parse_aggs("ZZT", {"status": "OK", "results": [{"c": 1}]}, NOW)
