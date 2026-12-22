"""FINRA short-sale data - free, no key (design: options-edge-and-one-page-research-design.md
section 6; verified live 2026-12-20).

* Daily short sale volume (Reg SHO): `https://cdn.finra.org/equity/regsho/daily/
  CNMSshvol{YYYYMMDD}.txt`, pipe-separated `Date|Symbol|ShortVolume|ShortExemptVolume|
  TotalVolume|Market`, last line = row count. Volumes can be fractional. A day without a file
  (weekend, holiday, not yet published) answers 403 -> None here.
  CAVEAT (flag FINRA_FACILITIES_ONLY): TotalVolume is the volume reported to FINRA facilities
  (off-exchange TRF / ADF / ORF), NOT consolidated volume; the short share is of that volume
  only and includes market-maker hedging - never read it as "share of all trading that was
  short".
* Short interest (twice a month, published about 7 business days after settlement):
  `POST https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest` with a
  symbol EQUAL filter and a settlementDate range (sorting needs the partition key, so rows
  are sorted here)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, PermissionDeniedError

CODE = "finra_short"
DAILY_URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day:%Y%m%d}.txt"
SI_URL = "https://api.finra.org/data/group/otcMarket/name/consolidatedShortInterest"
USER_AGENT = "PersonalQuantPlatform/1.0 (research; read-only)"
RETRY = RetryPolicy(max_attempts=3)
LIMITS = (RateLimit(calls=2, per_seconds=1),)  # self-imposed
HEADER = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market"


@dataclass(frozen=True)
class ShortVolume:
    day: date
    symbol: str
    short_volume: Decimal
    short_exempt_volume: Decimal
    total_volume: Decimal  # FINRA facilities only (see module doc)
    markets: str

    @property
    def short_ratio(self) -> Decimal | None:
        return self.short_volume / self.total_volume if self.total_volume > 0 else None


@dataclass(frozen=True)
class ShortInterest:
    settlement_date: date
    symbol: str
    short_interest: int
    previous_short_interest: int | None
    change_pct: float | None
    avg_daily_volume: int | None
    days_to_cover: float | None
    market: str | None


def _dec(v: str, what: str) -> Decimal:
    try:
        return Decimal(v)
    except InvalidOperation:
        raise DataFormatError(CODE, f"daily file: bad {what} {v!r}") from None


def parse_daily(text: str, symbols: set[str] | None = None) -> list[ShortVolume]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines or lines[0] != HEADER:
        raise DataFormatError(CODE, "daily file: unexpected header")
    out = []
    for ln in lines[1:]:
        parts = ln.split("|")
        if len(parts) == 1 and parts[0].isdigit():  # trailing row count
            continue
        if len(parts) != 6:
            raise DataFormatError(CODE, f"daily file: {len(parts)} fields in {ln[:40]!r}")
        d, sym, sv, sev, tv, mk = parts
        if symbols is not None and sym not in symbols:
            continue
        day = date(int(d[:4]), int(d[4:6]), int(d[6:8]))
        out.append(ShortVolume(day, sym, _dec(sv, "ShortVolume"), _dec(sev, "ShortExemptVolume"),
                               _dec(tv, "TotalVolume"), mk))  # fmt: skip
    return out


def _int(v: Any) -> int | None:
    return int(v) if isinstance(v, int | float) else None


def _float(v: Any) -> float | None:
    return float(v) if isinstance(v, int | float) else None


def parse_short_interest(rows: Any) -> list[ShortInterest]:
    if not isinstance(rows, list):
        raise DataFormatError(CODE, "short interest: response is not a list")
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("settlementDate") or "symbolCode" not in r:
            raise DataFormatError(CODE, "short interest: row without settlementDate / symbol")
        qty = _int(r.get("currentShortPositionQuantity"))
        if qty is None:
            raise DataFormatError(CODE, "short interest: currentShortPositionQuantity missing")
        out.append(ShortInterest(
            date.fromisoformat(str(r["settlementDate"])), str(r["symbolCode"]), qty,
            _int(r.get("previousShortPositionQuantity")), _float(r.get("changePercent")),
            _int(r.get("averageDailyVolumeQuantity")), _float(r.get("daysToCoverQuantity")),
            r.get("marketClassCode"),
        ))  # fmt: skip
    out.sort(key=lambda x: x.settlement_date)
    return out


class FinraShortProvider:
    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 30.0) -> None:  # fmt: skip
        self._http = JsonHttpClient(
            CODE, transport=transport, timeout_s=timeout_s, retry=RETRY, limits=LIMITS,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )  # fmt: skip

    async def daily_short_volume(
        self, day: date, symbols: set[str] | None = None
    ) -> list[ShortVolume] | None:
        """None when FINRA has no file for that day (weekend, holiday, not yet published)."""
        try:
            text, _ = await self._http.get_text(DAILY_URL.format(day=day), "regsho_daily")
        except PermissionDeniedError:
            return None
        return parse_daily(text, symbols)

    async def short_volume_history(
        self, symbols: set[str], end: date, sessions: int = 20, max_days: int = 45
    ) -> list[ShortVolume]:
        """Walk back from `end` until `sessions` daily files were found (at most `max_days`
        calendar days, weekends skipped without a request)."""
        out: list[ShortVolume] = []
        found, day = 0, end
        while found < sessions and (end - day).days < max_days:
            if day.weekday() < 5:
                rows = await self.daily_short_volume(day, symbols)
                if rows is not None:
                    found += 1
                    out.extend(rows)
            day -= timedelta(days=1)
        out.sort(key=lambda x: (x.symbol, x.day))
        return out

    async def short_interest(self, symbol: str, start: date, end: date) -> list[ShortInterest]:
        body = {
            "limit": 200,
            "compareFilters": [
                {"compareType": "EQUAL", "fieldName": "symbolCode", "fieldValue": symbol.upper()}
            ],
            "dateRangeFilters": [
                {
                    "fieldName": "settlementDate",
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                }
            ],
        }
        payload, _ = await self._http.post_json(SI_URL, "short_interest", body)
        return parse_short_interest(payload)
