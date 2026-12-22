"""US Treasury Fiscal Data (official, no key; 2026-12-19). Documented: base
https://api.fiscaldata.treasury.gov/services/api/fiscal_service, endpoints
/v2/accounting/od/debt_to_penny and /v2/accounting/od/avg_interest_rates, parameters fields=,
filter=field:op:value, sort=, format=json, page[size]=; every value is a STRING ("null" for
nulls). record_date is the date the figure refers to; the publication time is not given (the
dataset pages state daily / monthly releases) - kept as observation dates only."""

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
CODE = "treasury_fiscal"
BASE = "https://api.fiscaldata.treasury.gov/services/api/fiscal_service"
DEBT = "v2/accounting/od/debt_to_penny"
RATES = "v2/accounting/od/avg_interest_rates"


@dataclass(frozen=True)
class FiscalRow:
    dataset: str
    record_date: date
    values: dict[str, Decimal | str | None]
    received_at: datetime


def _value(v: Any) -> Decimal | str | None:
    if v is None or v == "null" or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return str(v)


def parse(payload: Any, dataset: str, received_at: datetime) -> list[FiscalRow]:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise DataFormatError(CODE, f"{dataset}: no data list")
    out = []
    for r in payload["data"]:
        try:
            d = date.fromisoformat(str(r["record_date"]))
        except (KeyError, ValueError):
            raise DataFormatError(CODE, f"{dataset}: row without a valid record_date") from None
        out.append(FiscalRow(dataset, d, {k: _value(v) for k, v in r.items()
                                          if k != "record_date"}, received_at))  # fmt: skip
    return out


class TreasuryFiscalProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY)

    async def _get(self, path: str, params: dict[str, Any]) -> tuple[list[FiscalRow], Any]:
        payload, raw = await self._http.get_json(f"{BASE}/{path}", path, params)
        return parse(payload, path, raw.received_at), raw

    async def debt_to_penny(self, since: date, page_size: int = 100) -> list[FiscalRow]:
        rows, _ = await self._get(DEBT, {
            "fields": "record_date,debt_held_public_amt,intragov_hold_amt,tot_pub_debt_out_amt",
            "filter": f"record_date:gte:{since.isoformat()}", "sort": "-record_date",
            "format": "json", "page[size]": page_size})  # fmt: skip
        return rows

    async def avg_interest_rates(self, since: date, page_size: int = 200) -> list[FiscalRow]:
        rows, _ = await self._get(RATES, {
            "fields": "record_date,security_type_desc,security_desc,avg_interest_rate_amt",
            "filter": f"record_date:gte:{since.isoformat()}", "sort": "-record_date",
            "format": "json", "page[size]": page_size})  # fmt: skip
        return rows
