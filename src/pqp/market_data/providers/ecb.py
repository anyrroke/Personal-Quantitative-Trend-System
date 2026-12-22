"""ECB Data Portal (official, no key; 2026-12-19). Documented syntax: https://data-api.ecb.europa.eu/
service/data/{flowRef}/{key}?format=jsondata&startPeriod=&endPeriod= (SDMX-JSON). The parser reads
the SDMX-JSON structure (dataSets[0].series -> observations keyed by the index of the TIME_PERIOD
dimension values). TIME_PERIOD is the observation period; release times are not in the data."""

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
CODE = "ecb"
BASE = "https://data-api.ecb.europa.eu/service/data"


@dataclass(frozen=True)
class EcbObservation:
    flow: str
    key: str
    period: str
    value: Decimal | None
    received_at: datetime


def parse(payload: Any, flow: str, key: str, received_at: datetime) -> list[EcbObservation]:
    try:
        series = payload["dataSets"][0]["series"]
        times = payload["structure"]["dimensions"]["observation"][0]["values"]
    except (KeyError, IndexError, TypeError):
        raise DataFormatError(CODE, f"{flow}/{key}: not an SDMX-JSON data message") from None
    out = []
    for s in series.values():
        for idx, obs in (s.get("observations") or {}).items():
            period = times[int(idx)].get("id")
            v = obs[0] if isinstance(obs, list) and obs else None
            try:
                val = Decimal(str(v)) if v is not None else None
            except InvalidOperation:
                val = None
            out.append(EcbObservation(flow, key, str(period), val, received_at))
    return sorted(out, key=lambda o: o.period)


class EcbProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY)

    async def series(self, flow: str, key: str, start: str, end: str | None = None
                     ) -> list[EcbObservation]:  # fmt: skip
        params: dict[str, Any] = {"format": "jsondata", "startPeriod": start}
        if end:
            params["endPeriod"] = end
        payload, raw = await self._http.get_json(f"{BASE}/{flow}/{key}", f"data/{flow}", params)
        return parse(payload, flow, key, raw.received_at)
