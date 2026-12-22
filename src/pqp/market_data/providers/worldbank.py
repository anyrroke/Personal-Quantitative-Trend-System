"""World Bank Indicators API v2 (official, no key; 2026-12-19). Documented: https://api.worldbank.org/v2/
country/{codes}/indicator/{code}?format=json&date=YYYY:YYYY&per_page=; the JSON response is
[page metadata, rows]. Row fields are taken from the real response (date, value, indicator,
country, countryiso3code, ...). `date` is the observation PERIOD (usually a year); the World
Bank's publication / revision time is not in the rows (latest revision only)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import DataFormatError

RETRY = RetryPolicy(max_attempts=3)  # backoff between attempts; 429 honours Retry-After
CODE = "worldbank"
BASE = "https://api.worldbank.org/v2"


@dataclass(frozen=True)
class IndicatorValue:
    country: str
    indicator: str
    period: str  # e.g. "2023"
    value: Decimal | None
    received_at: datetime
    flags: tuple[str, ...] = ("LATEST_REVISION_ONLY",)


def parse(payload: Any, received_at: datetime) -> list[IndicatorValue]:
    if not isinstance(payload, list) or len(payload) < 2:
        if (
            isinstance(payload, list)
            and payload
            and isinstance(payload[0], dict)
            and payload[0].get("message")
        ):
            raise DataFormatError(CODE, f"error message: {str(payload[0]['message'])[:160]}")
        raise DataFormatError(CODE, "expected [metadata, rows]")
    rows = payload[1] or []
    out = []
    for r in rows:
        v = r.get("value")
        try:
            val = Decimal(str(v)) if v is not None else None
        except InvalidOperation:
            val = None
        country = str(r.get("countryiso3code") or (r.get("country") or {}).get("id", ""))
        ind = str((r.get("indicator") or {}).get("id", ""))
        out.append(IndicatorValue(country, ind, str(r.get("date")), val, received_at))
    return out


class WorldBankProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY)

    async def indicator(self, country: str, indicator: str, start: int, end: int
                        ) -> list[IndicatorValue]:  # fmt: skip
        payload, raw = await self._http.get_json(
            f"{BASE}/country/{country}/indicator/{indicator}", "indicator",
            {"format": "json", "date": f"{start}:{end}", "per_page": 200})  # fmt: skip
        return parse(payload, raw.received_at)
