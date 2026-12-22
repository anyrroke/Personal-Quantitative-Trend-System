"""BLS Public Data API (official; 2026-12-19). Documented: v1 unregistered (25 queries / day, 25
series, 10 years), v2 registered (500 / day, 50 series, 20 years); GET .../publicAPI/v2/timeseries/
data/{series}; POST .../timeseries/data/ with seriesid / startyear / endyear / registrationkey.
Response: status, message, Results.series[].data[] (year, period, periodName, value, latest,
footnotes). An HTTP 200 with status != REQUEST_SUCCEEDED is a FAILURE (limit / invalid series),
never data. Without BLS_API_KEY the v1 endpoint is used (its path is verified by the real
response). `year` + `period` (M01..M12, M13 = annual average) is the reference PERIOD; release
times are not in the response."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, RateLimitedError

RETRY = RetryPolicy(max_attempts=3)  # backoff between attempts; 429 honours Retry-After
CODE = "bls"
V1 = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
V2 = "https://api.bls.gov/publicAPI/v2/timeseries/data/"


@dataclass(frozen=True)
class BlsObservation:
    series_id: str
    year: int
    period: str  # M01..M12, M13 (annual), Q01.., S01..
    value: Decimal | None
    latest: bool
    footnotes: tuple[str, ...]
    received_at: datetime


def parse(payload: Any, received_at: datetime) -> list[BlsObservation]:
    if not isinstance(payload, dict):
        raise DataFormatError(CODE, "response is not a JSON object")
    status = str(payload.get("status", ""))
    if status != "REQUEST_SUCCEEDED":
        msg = " ".join(str(m) for m in payload.get("message") or [])[:200]
        if "threshold" in msg.lower() or "limit" in msg.lower():
            raise RateLimitedError(CODE, f"{status}: {msg}")
        raise DataFormatError(CODE, f"{status or 'NO_STATUS'}: {msg}")
    out = []
    for s in (payload.get("Results") or {}).get("series", []):
        sid = str(s.get("seriesID"))
        for d in s.get("data", []):
            try:
                v = Decimal(str(d.get("value"))) if d.get("value") not in (None, "-") else None
            except InvalidOperation:
                v = None
            out.append(BlsObservation(sid, int(d["year"]), str(d["period"]), v,
                                      str(d.get("latest", "")).lower() == "true",
                                      tuple(str(f.get("text")) for f in d.get("footnotes") or []
                                            if isinstance(f, dict) and f.get("text")),
                                      received_at))  # fmt: skip
    return out


class BlsProvider:
    code = CODE

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, retry=RETRY)

    @property
    def registered(self) -> bool:
        k = self.settings.bls_api_key
        return k is not None and bool(k.get_secret_value())

    async def series(self, series_ids: Sequence[str], start_year: int, end_year: int
                     ) -> list[BlsObservation]:  # fmt: skip
        if self.registered:
            key = self.settings.bls_api_key.get_secret_value()  # type: ignore[union-attr]
            body = {
                "seriesid": list(series_ids)[:50],
                "startyear": str(start_year),
                "endyear": str(end_year),
                "registrationkey": key,
            }
            public = {k: v for k, v in body.items() if k != "registrationkey"}
            payload, raw = await self._http.post_json(V2, "v2/timeseries", body,
                                                      public_body=public)  # fmt: skip
            return parse(payload, raw.received_at)
        out: list[BlsObservation] = []
        for sid in list(series_ids)[:25]:  # v1: one GET per series (25 queries / day)
            payload, raw = await self._http.get_json(f"{V1}{sid}", "v1/timeseries",
                                                     {"startyear": str(start_year),
                                                      "endyear": str(end_year)})  # fmt: skip
            out += parse(payload, raw.received_at)
        return out
