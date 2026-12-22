"""CFTC Commitments of Traders via the public Socrata API (no token; 2026-12-19). Documented
datasets: Legacy Futures Only 6dca-aqww (also Disaggregated 72hh-3qpy, TFF gpe5-46if) at
https://publicreporting.cftc.gov/resource/<id>.json; without an app token the IP throttle is lower
(HTTP 429). SoQL parameters ($where, $order, $limit) are verified by the real response.
`report_date_as_yyyy_mm_dd` is the POSITION date (Tuesday); the CFTC publishes it later (normally
the following Friday) - the publication time is NOT in the data and is never set to the report
date (publication = unknown, `PUBLISHED_AFTER_REPORT_DATE`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import DataFormatError

RETRY = RetryPolicy(max_attempts=3)  # backoff between attempts; 429 honours Retry-After
CODE = "cftc_cot"
BASE = "https://publicreporting.cftc.gov/resource"
LEGACY_FUTURES = "6dca-aqww"
FIELDS = ("open_interest_all", "noncomm_positions_long_all", "noncomm_positions_short_all",
          "noncomm_postions_spread_all", "comm_positions_long_all", "comm_positions_short_all",
          "nonrept_positions_long_all", "nonrept_positions_short_all")  # fmt: skip


@dataclass(frozen=True)
class CotRow:
    report_date: date  # position date, NOT the publication date
    market: str
    contract_code: str | None
    values: dict[str, Decimal | None]
    received_at: datetime
    flags: tuple[str, ...] = ("PUBLISHED_AFTER_REPORT_DATE", "PUBLICATION_TIME_UNKNOWN")


def _dec(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except InvalidOperation:
        return None


def parse(payload: Any, received_at: datetime) -> list[CotRow]:
    if not isinstance(payload, list):
        raise DataFormatError(CODE, "expected a JSON list")
    out = []
    for r in payload:
        try:
            d = date.fromisoformat(str(r["report_date_as_yyyy_mm_dd"])[:10])
        except (KeyError, ValueError):
            raise DataFormatError(CODE, "row without report_date_as_yyyy_mm_dd") from None
        out.append(CotRow(d, str(r.get("market_and_exchange_names", "")),
                          r.get("cftc_contract_market_code"),
                          {f: _dec(r.get(f)) for f in FIELDS}, received_at))  # fmt: skip
    return out


class CftcCotProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY)

    async def legacy_futures(self, market_codes: tuple[str, ...], limit: int = 50) -> list[CotRow]:
        """Latest reports of the given CFTC contract market codes (e.g. 13874A = E-mini S&P 500,
        209742 = Nasdaq-100 mini - codes as delivered by the dataset)."""
        codes = ",".join(f"'{c}'" for c in market_codes)
        payload, raw = await self._http.get_json(
            f"{BASE}/{LEGACY_FUTURES}.json", "legacy_futures_only",
            {"$where": f"cftc_contract_market_code in({codes})",
             "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": limit})  # fmt: skip
        return parse(payload, raw.received_at)
