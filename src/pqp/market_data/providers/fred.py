"""FRED / ALFRED adapter: series metadata, observations with real-time periods, vintage dates.

* With `vintages=True` every historical vintage is fetched (realtime 1776-07-04 .. 9999-12-31),
  so a value can be reconstructed as it was known on any past date.
* A vintage's publication time of day is not delivered; it is assumed public only at the END
  of its realtime_start date in St. Louis time (conservative, see `vintage_publication`).
* FRED's missing marker "." becomes value None, never zero or an interpolation.
* Requires FRED_API_KEY; it is sent only as a query parameter and redacted everywhere.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from pqp.core.config import Settings
from pqp.core.enums import AssetType, ProviderState
from pqp.core.errors import MissingCredentialsError
from pqp.core.models import MacroObservation
from pqp.core.models.pit import MacroSeriesInfo, MacroVintageValue
from pqp.market_data.http_client import (
    DEFAULT_MAX_RETRY_WAIT_S,
    JsonHttpClient,
    RateLimiter,
    Sleep,
)
from pqp.market_data.providers.base import (
    Capability,
    CapabilitySpec,
    FetchResult,
    Latency,
    MacroDataProvider,
    MacroRequest,
    ProviderDescriptor,
    ProviderHealth,
    RawBatch,
    RawEnvelope,
)
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, ProviderError

CODE = "fred"
BASE = "https://api.stlouisfed.org/fred"
CENTRAL = ZoneInfo("America/Chicago")
ALL_REALTIME = ("1776-07-04", "9999-12-31")
OPEN_END = date(9999, 12, 31)
PAGE_LIMIT = 100_000
MISSING = "."


def vintage_publication(realtime_start: date) -> datetime:
    """End of the vintage date in St. Louis (start of the next day there), as UTC."""
    nxt = datetime.combine(realtime_start + timedelta(days=1), datetime.min.time(), CENTRAL)
    return nxt.astimezone(UTC)


def _date(value: Any, what: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise DataFormatError(CODE, f"bad {what} {value!r}") from None


def parse_series(payload: Any, received_at: datetime) -> MacroSeriesInfo:
    try:
        row = payload["seriess"][0]
        return MacroSeriesInfo(
            source=CODE,
            source_ts=received_at,
            received_at=received_at,
            source_series_id=str(row["id"]),
            title=str(row["title"]),
            frequency=str(row["frequency"]),
            frequency_short=str(row["frequency_short"]),
            units=str(row["units"]),
            units_short=row.get("units_short"),
            seasonal_adjustment=str(row["seasonal_adjustment"]),
            seasonal_adjustment_short=row.get("seasonal_adjustment_short"),
            observation_start=_date(row["observation_start"], "observation_start")
            if row.get("observation_start")
            else None,
            observation_end=_date(row["observation_end"], "observation_end")
            if row.get("observation_end")
            else None,
            last_updated=row.get("last_updated"),
            notes=row.get("notes"),
        )
    except (KeyError, IndexError, TypeError) as exc:
        raise DataFormatError(CODE, f"series payload: {exc!r}") from None


def parse_observations(
    series_id: str, payload: Any, received_at: datetime
) -> tuple[list[MacroVintageValue], list[str], int]:
    """(rows, issues, duplicates). Rows with an unparsable value are skipped and reported;
    '.' is a reported missing value (value None)."""
    if not isinstance(payload, dict) or not isinstance(payload.get("observations"), list):
        raise DataFormatError(CODE, "observations payload without an observations list")
    rows: list[MacroVintageValue] = []
    issues: list[str] = []
    seen: set[tuple[date, date]] = set()
    duplicates = 0
    for i, obs in enumerate(payload["observations"]):
        try:
            observation = _date(obs["date"], "date")
            start = _date(obs["realtime_start"], "realtime_start")
            end = _date(obs["realtime_end"], "realtime_end")
            raw_value = str(obs["value"])
        except (KeyError, TypeError, DataFormatError) as exc:
            issues.append(f"observation {i} skipped: {exc!r}")
            continue
        if (observation, start) in seen:
            duplicates += 1
            continue
        seen.add((observation, start))
        if raw_value.strip() == MISSING:
            value = None
        else:
            try:
                value = Decimal(raw_value)
            except InvalidOperation:
                issues.append(f"{series_id} {observation} @{start}: non-numeric {raw_value!r}")
                continue
            if not value.is_finite():
                issues.append(f"{series_id} {observation} @{start}: non-finite {raw_value!r}")
                continue
        published = vintage_publication(start)
        rows.append(
            MacroVintageValue(
                source=CODE,
                source_ts=published,
                received_at=received_at,
                source_series_id=series_id,
                observation_date=observation,
                realtime_start=start,
                realtime_end=None if end >= OPEN_END else end,
                value=value,
                raw_value=raw_value,
                published_at=published,
                knowledge_time=received_at,
            )
        )
    return rows, issues, duplicates


class FredProvider(MacroDataProvider):
    descriptor = ProviderDescriptor(
        code=CODE,
        display_name="FRED / ALFRED (Federal Reserve Bank of St. Louis)",
        capabilities=(
            CapabilitySpec(
                Capability.MACRO_SERIES,
                asset_types=frozenset(AssetType),
                latency=Latency.UNKNOWN,
                notes="observations with ALFRED real-time periods (vintages)",
            ),
        ),
        credentials=("fred_api_key",),
    )

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        limits: Sequence[RateLimit] = (),
        rate_limiter: RateLimiter | None = None,
        retry: RetryPolicy | None = None,
        timeout_s: float = 30.0,
        max_retry_wait_s: float = DEFAULT_MAX_RETRY_WAIT_S,
        clock: Callable[[], datetime] | None = None,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        """`rate_limiter` is the provider's shared limiter (ProviderRegistry passes the one of
        its RateLimiterRegistry); `limits` alone gives this instance a private limiter.
        Without `retry` every request is tried once."""
        super().__init__(settings)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._transport = transport
        self._limiter = rate_limiter or (RateLimiter(limits) if limits else None)
        self._retry = retry
        self._timeout = timeout_s
        self._max_wait = max_retry_wait_s
        self._sleep = sleep
        self._http: JsonHttpClient | None = None

    def now(self) -> datetime:
        return self._clock()

    def _key(self) -> str:
        key = self.settings.fred_api_key
        if key is None or not key.get_secret_value():
            raise MissingCredentialsError("FRED", ["FRED_API_KEY"])
        return key.get_secret_value()

    def _client(self) -> JsonHttpClient:
        """One client per adapter instance (shared limiter, retries inside every request)."""
        if self._http is None:
            self._http = JsonHttpClient(
                CODE,
                secret_params=("api_key",),
                transport=self._transport,
                timeout_s=self._timeout,
                limiter=self._limiter,
                retry=self._retry,
                max_retry_wait_s=self._max_wait,
                clock=self._clock,
                sleep=self._sleep,
            )
        return self._http

    def _params(self, **params: Any) -> dict[str, Any]:
        return {"api_key": self._key(), "file_type": "json", **params}

    async def fetch_series_info(self, series_id: str) -> tuple[MacroSeriesInfo, RawEnvelope]:
        payload, raw = await self._client().get_json(
            f"{BASE}/series", "series", self._params(series_id=series_id)
        )
        return parse_series(payload, raw.received_at), raw

    async def fetch_vintage_dates(self, series_id: str) -> tuple[list[date], RawEnvelope]:
        payload, raw = await self._client().get_json(
            f"{BASE}/series/vintagedates", "series/vintagedates", self._params(series_id=series_id)
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("vintage_dates"), list):
            raise DataFormatError(CODE, "vintagedates payload without vintage_dates")
        return [_date(d, "vintage date") for d in payload["vintage_dates"]], raw

    async def fetch_vintages(self, request: MacroRequest) -> FetchResult[MacroVintageValue]:
        """All rows of the request, page by page (realtime periods kept)."""
        params: dict[str, Any] = {"series_id": request.source_series_id, "limit": PAGE_LIMIT}
        if request.start:
            params["observation_start"] = request.start.isoformat()
        if request.end:
            params["observation_end"] = request.end.isoformat()
        if request.vintages:
            params["realtime_start"], params["realtime_end"] = ALL_REALTIME
        client = self._client()
        batches: list[RawBatch[MacroVintageValue]] = []
        issues: list[str] = []
        offset = 0
        while True:
            payload, raw = await client.get_json(
                f"{BASE}/series/observations",
                "series/observations",
                self._params(**params, offset=offset),
            )
            rows, row_issues, duplicates = parse_observations(
                request.source_series_id, payload, raw.received_at
            )
            issues.extend(row_issues)
            if duplicates:
                issues.append(f"{duplicates} duplicate observation rows ignored")
            batches.append(RawBatch[MacroVintageValue](raw=raw, records=tuple(rows)))
            count = int(payload.get("count", len(payload["observations"])))
            offset += len(payload["observations"])
            if offset >= count or not payload["observations"]:
                break
        return FetchResult[MacroVintageValue](batches=tuple(batches), unavailable=tuple(issues))

    async def fetch_macro(self, request: MacroRequest) -> FetchResult[MacroObservation]:
        result = await self.fetch_vintages(request)
        batches = tuple(
            RawBatch[MacroObservation](
                raw=b.raw,
                records=tuple(
                    MacroObservation(
                        source=CODE,
                        source_ts=r.source_ts,
                        received_at=r.received_at,
                        source_series_id=r.source_series_id,
                        observation_date=r.observation_date,
                        vintage_date=r.realtime_start,
                        value=r.value,
                        published_at=r.published_at,
                        knowledge_time=r.knowledge_time,
                    )
                    for r in b.records
                ),
            )
            for b in result.batches
        )
        return FetchResult[MacroObservation](batches=batches, unavailable=result.unavailable)

    async def verify(self) -> ProviderHealth:
        """Real minimal call (metadata of one series). Without FRED_API_KEY nothing is sent."""
        checked_at = self.now()
        if self.settings.fred_api_key is None or not self.settings.fred_api_key.get_secret_value():
            return ProviderHealth(
                source=CODE,
                checked_at=checked_at,
                state=ProviderState.MISSING_CREDENTIALS,
                message="FRED_API_KEY is not configured",
            )
        started = time.monotonic()
        try:
            info, _ = await self.fetch_series_info("DGS10")
        except ProviderError as exc:
            return ProviderHealth(
                source=CODE,
                checked_at=checked_at,
                state=exc.state,
                capabilities={Capability.MACRO_SERIES: exc.state},
                message=str(exc)[:500],
            )
        return ProviderHealth(
            source=CODE,
            checked_at=checked_at,
            state=ProviderState.OK,
            capabilities={Capability.MACRO_SERIES: ProviderState.OK},
            latency_ms=round((time.monotonic() - started) * 1000),
            details={"series": info.source_series_id, "title": info.title},
        )
