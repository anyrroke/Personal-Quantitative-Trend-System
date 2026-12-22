"""SYNTHETIC mock HTTP responses for the SEC EDGAR and FRED adapters (P2 tests).

Shapes follow the documented EDGAR (submissions / companyfacts) and FRED (series /
series/observations / series/vintagedates) JSON structures; every number, CIK, accession and
series id is ARTIFICIAL (CIK 0000999998/0000999999, series ids prefixed ZZ) and must never be
mistaken for real data or written to a production table.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

CIK_A = "0000999999"  # fiscal year ends 30 September
CIK_B = "0000999998"  # fiscal year = calendar year


def acc(n: str) -> str:
    return f"0000999999-{n}"


# (accession, form, filingDate, reportDate, acceptanceDateTime, items)
FILINGS_A_RECENT = [
    (acc("25-000001"), "10-Q", "2025-02-05", "2024-12-31", "2025-02-05T16:05:00.000Z", ""),
    (acc("25-000002"), "10-Q", "2025-05-06", "2025-03-31", "2025-05-06T16:10:00.000Z", ""),
    (acc("25-000003"), "10-Q", "2025-08-05", "2025-06-30", "2025-08-05T16:15:00.000Z", ""),
    (acc("25-000004"), "8-K", "2025-08-20", "2025-08-19", "2025-08-20T08:00:00.000Z", "2.02,9.01"),
    (acc("25-000005"), "10-K", "2025-11-14", "2025-09-30", "2025-11-14T17:00:00.000Z", ""),
    (acc("26-000001"), "10-K/A", "2026-01-20", "2025-09-30", "2026-01-20T12:00:00.000Z", ""),
    (acc("26-000002"), "10-Q", "2026-02-04", "2025-12-31", "", ""),  # no acceptance time
]
FILINGS_A_OLD = [  # served from the paginated "files" entry
    (acc("24-000010"), "10-K", "2024-11-15", "2024-09-30", "2024-11-15T16:30:00.000Z", ""),
]


def _columns(rows: list[tuple[str, ...]]) -> dict[str, list[str]]:
    return {
        "accessionNumber": [r[0] for r in rows],
        "form": [r[1] for r in rows],
        "filingDate": [r[2] for r in rows],
        "reportDate": [r[3] for r in rows],
        "acceptanceDateTime": [r[4] for r in rows],
        "items": [r[5] for r in rows],
        "primaryDocument": [f"doc{i}.htm" for i in range(len(rows))],
    }


def submissions_a() -> dict[str, Any]:
    return {
        "cik": "999999", "name": "ZZ SYNTHETIC CORP", "tickers": ["ZZSYN"],
        "exchanges": ["Nasdaq"], "fiscalYearEnd": "0930",
        "filings": {"recent": _columns(FILINGS_A_RECENT),
                    "files": [{"name": "CIK0000999999-submissions-001.json"}]},
    }  # fmt: skip


def submissions_b() -> dict[str, Any]:
    rows = [(f"0000999998-25-00000{q}", "10-Q", f"2025-0{2 + 3 * q}-05", "", "", "")
            for q in (1,)]  # fmt: skip
    return {"cik": "999998", "name": "ZZ CALENDAR INC", "tickers": ["ZZCAL"],
            "fiscalYearEnd": "1231",
            "filings": {"recent": _columns(rows), "files": []}}  # fmt: skip


def e(start: str | None, end: str, val: Any, accn: str, form: str, filed: str,
      fy: int = 2025, fp: str = "Q1") -> dict[str, Any]:  # fmt: skip
    out = {"end": end, "val": val, "accn": accn, "fy": fy, "fp": fp, "form": form, "filed": filed}
    if start:
        out["start"] = start
    return out


Q1, Q2, Q3, K25, K25A, Q1N, K24 = (acc("25-000001"), acc("25-000002"), acc("25-000003"),
                                   acc("25-000005"), acc("26-000001"), acc("26-000002"),
                                   acc("24-000010"))  # fmt: skip


def company_facts_a() -> dict[str, Any]:
    revenue = [
        e("2023-10-01", "2024-09-30", 400, K24, "10-K", "2024-11-15", 2024, "FY"),
        e("2024-10-01", "2024-12-31", 100, Q1, "10-Q", "2025-02-05"),
        e("2024-10-01", "2024-12-31", 100, Q1, "10-Q", "2025-02-05"),  # exact duplicate
        e("2025-01-01", "2025-03-31", 110, Q2, "10-Q", "2025-05-06", fp="Q2"),
        e("2024-10-01", "2025-03-31", 210, Q2, "10-Q", "2025-05-06", fp="Q2"),
        e("2024-10-01", "2025-06-30", 330, Q3, "10-Q", "2025-08-05", fp="Q3"),
        e("2024-10-01", "2025-09-30", 460, K25, "10-K", "2025-11-14", fp="FY"),
        e(
            "2023-10-01", "2024-09-30", 405, K25, "10-K", "2025-11-14", fp="FY"
        ),  # restated comparative
        e("2024-10-01", "2025-09-30", 470, K25A, "10-K/A", "2026-01-20", fp="FY"),
        e("2025-10-01", "2025-12-31", 125, Q1N, "10-Q", "2026-02-04", 2026),
        e("2024-10-01", "2024-11-30", 70, Q1, "10-Q", "2025-02-05"),  # 61 days: non-standard
    ]
    return {
        "cik": 999999, "entityName": "ZZ SYNTHETIC CORP",
        "facts": {
            "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
                e(None, "2025-01-31", 1000, Q1, "10-Q", "2025-02-05")]}}},
            "us-gaap": {
                "Revenues": {"units": {"USD": revenue}},
                "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": [
                    e("2024-10-01", "2024-12-31", 99, Q1, "10-Q", "2025-02-05")]}},
                "GrossProfit": {"units": {"USD": [  # same tag, same filing, two values
                    e("2024-10-01", "2024-12-31", 50, Q1, "10-Q", "2025-02-05"),
                    e("2024-10-01", "2024-12-31", 51, Q1, "10-Q", "2025-02-05")]}},
                "NetIncomeLoss": {"units": {"USD": [
                    e("2024-10-01", "2024-12-31", 30, Q1, "10-Q", "2025-02-05")]}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
                    e("2024-10-01", "2025-09-30", 200, K25, "10-K", "2025-11-14", fp="FY")]}},
                "PaymentsToAcquirePropertyPlantAndEquipment": {"units": {"USD": [
                    e("2024-10-01", "2025-09-30", 50, K25, "10-K", "2025-11-14", fp="FY")]}},
                "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [
                    e(None, "2024-12-31", 80, Q1, "10-Q", "2025-02-05")]}},
                "LongTermDebtNoncurrent": {"units": {"USD": [
                    e(None, "2025-09-30", 300, K25, "10-K", "2025-11-14", fp="FY")]}},
                "LongTermDebtCurrent": {"units": {"USD": [
                    e(None, "2025-09-30", 20, K25, "10-K", "2025-11-14", fp="FY")]}},
                "EarningsPerShareBasic": {"units": {"USD/shares": [
                    e("2024-10-01", "2024-12-31", 0.5, Q1, "10-Q", "2025-02-05")]}},
                "EarningsPerShareDiluted": {"units": {"USD": [  # wrong unit for EPS
                    e("2024-10-01", "2024-12-31", 0.49, Q1, "10-Q", "2025-02-05")]}},
                "WeightedAverageNumberOfSharesOutstandingBasic": {"units": {"shares": [
                    e("2024-10-01", "2025-09-30", 990, K25, "10-K", "2025-11-14", fp="FY"),
                    e("2024-10-01", "2024-12-31", -5, Q1, "10-Q", "2025-02-05")]}},
                "WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
                    e("2024-10-01", "2025-09-30", 1010, K25, "10-K", "2025-11-14", fp="FY")]}},
                "OperatingIncomeLoss": {"units": {"USD": [
                    e("2024-10-01", "2024-12-31", "abc", Q1, "10-Q", "2025-02-05")]}},
                "SomeUnmappedTag": {"units": {"USD": [
                    e("2024-10-01", "2024-12-31", 1, Q1, "10-Q", "2025-02-05")]}},
            },
        },
    }  # fmt: skip


def company_facts_b() -> dict[str, Any]:
    return {"cik": 999998, "entityName": "ZZ CALENDAR INC", "facts": {"us-gaap": {
        "Revenues": {"units": {"USD": [e("2025-01-01", "2025-03-31", 55, "0000999998-25-000001",
                                         "10-Q", "2025-05-05")]}}}}}  # fmt: skip


TICKERS = {"0": {"cik_str": 999999, "ticker": "zzsyn", "title": "ZZ SYNTHETIC CORP"},
           "1": {"cik_str": 999998, "ticker": "ZZCAL", "title": "ZZ CALENDAR INC"}}  # fmt: skip

# ---- FRED --------------------------------------------------------------------------------------

SERIES = {
    "ZZGDP": ("Synthetic Gross Product", "Quarterly", "Q", "Billions of Dollars", "SAAR"),
    "ZZPAY": ("Synthetic Payrolls", "Monthly", "M", "Thousands of Persons", "SA"),
    "ZZRATE": ("Synthetic Rate", "Daily", "D", "Percent", "NSA"),
}
OBS = {
    "ZZGDP": [  # one quarter revised twice, then a new quarter
        ("2025-04-01", "2025-07-30", "2025-08-27", "100.0"),
        ("2025-04-01", "2025-08-28", "2025-09-24", "101.0"),
        ("2025-04-01", "2025-09-25", "9999-12-31", "102.0"),
        ("2025-07-01", "2025-10-30", "9999-12-31", "105.0"),
    ],
    "ZZPAY": [("2025-09-01", "2025-10-03", "9999-12-31", "160000")],
    "ZZRATE": [
        ("2025-07-01", "2025-07-02", "9999-12-31", "4.5"),
        ("2025-07-04", "2025-07-07", "9999-12-31", "."),  # holiday: reported missing
        ("2025-07-07", "2025-07-08", "9999-12-31", "bad"),  # malformed: skipped + reported
        ("2025-07-01", "2025-07-02", "9999-12-31", "4.5"),  # duplicate row
    ],
}
VINTAGES = {"ZZGDP": ["2025-07-30", "2025-08-28", "2025-09-25", "2025-10-30"]}


def fred_series(series_id: str) -> dict[str, Any]:
    title, freq, fshort, units, sa = SERIES[series_id]
    return {"seriess": [{"id": series_id, "realtime_start": "2026-11-14",
                         "realtime_end": "2026-11-14", "title": title,
                         "observation_start": "2025-01-01", "observation_end": "2025-12-31",
                         "frequency": freq, "frequency_short": fshort, "units": units,
                         "units_short": units, "seasonal_adjustment": sa,
                         "seasonal_adjustment_short": sa, "last_updated": "2025-10-30",
                         "notes": "SYNTHETIC"}]}  # fmt: skip


def fred_observations(series_id: str, offset: int, limit: int) -> dict[str, Any]:
    rows = OBS[series_id]
    page = rows[offset : offset + limit]
    return {"count": len(rows), "offset": offset, "limit": limit,
            "observations": [{"date": d, "realtime_start": s, "realtime_end": t, "value": v}
                             for d, s, t, v in page]}  # fmt: skip


class Router:
    """httpx.MockTransport handler; records every request (to assert headers / redaction)."""

    def __init__(self, page_limit: int | None = None,
                 override: Callable[[httpx.Request], httpx.Response | None] | None = None,
                 ) -> None:  # fmt: skip
        self.requests: list[httpx.Request] = []
        self.page_limit = page_limit
        self.override = override

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.override is not None:
            forced = self.override(request)
            if forced is not None:
                return forced
        url, q = request.url, request.url.params
        path = url.path
        if url.host == "data.sec.gov":
            if path == f"/submissions/CIK{CIK_A}.json":
                return httpx.Response(200, json=submissions_a())
            if path == f"/submissions/CIK{CIK_B}.json":
                return httpx.Response(200, json=submissions_b())
            if path == "/submissions/CIK0000999999-submissions-001.json":
                return httpx.Response(200, json=_columns(FILINGS_A_OLD))
            if path == f"/api/xbrl/companyfacts/CIK{CIK_A}.json":
                return httpx.Response(200, json=company_facts_a())
            if path == f"/api/xbrl/companyfacts/CIK{CIK_B}.json":
                return httpx.Response(200, json=company_facts_b())
            return httpx.Response(404, json={"message": "not found"})
        if url.host == "www.sec.gov" and path == "/files/company_tickers.json":
            return httpx.Response(200, json=TICKERS)
        if url.host == "api.stlouisfed.org":
            sid = q.get("series_id", "")
            if sid not in SERIES:
                return httpx.Response(400, json={"error_message": "bad series"})
            if path == "/fred/series":
                return httpx.Response(200, json=fred_series(sid))
            if path == "/fred/series/vintagedates":
                return httpx.Response(200, json={"vintage_dates": VINTAGES.get(sid, [])})
            if path == "/fred/series/observations":
                limit = self.page_limit or int(q.get("limit", "100000"))
                return httpx.Response(200, json=fred_observations(sid, int(q.get("offset", "0")),
                                                                  limit))  # fmt: skip
        return httpx.Response(404, json={})
