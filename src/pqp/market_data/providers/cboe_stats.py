"""Cboe market-wide volatility and options statistics - public, no key (2026-12-19, LIVE_OBSERVED).

Separate from cboe.py (the delayed option chain): this module only reads two public Cboe sources.

1. Volatility index history CSV (observed 2026-12-19, full daily history):
   https://cdn.cboe.com/api/global/us_indices/daily_prices/{NAME}_History.csv (HTTP 307 to
   cdn-api.cboe.com). VIX / VIX9D / VIX3M: "DATE,OPEN,HIGH,LOW,CLOSE"; VVIX: "DATE,VVIX";
   SKEW: "DATE,SKEW". DATE is MM/DD/YYYY. Values are index levels.
2. Daily options market statistics (observed 2026-12-19, dates from 2019-10-07):
   https://www.cboe.com/markets/us/options/market-statistics/daily/?dt=YYYY-MM-DD . The page has no
   CSV; its data is embedded as JSON in the Next.js payload (self.__next_f.push chunks):
   {"data": {"optionsData": {"ratios": [{"name", "value"}], "<SECTION>": [{"name": "VOLUME" |
   "OPEN INTEREST", "call", "put", "total"}], ...}, "selectedDate", "minDate", "prevTradingDay"}}.
   optionsData is null on a non-trading day. This embedding is NOT a documented API: if Cboe
   changes the page, parsing fails loudly with DataFormatError (never guesses).
Volumes are Cboe-listed products as Cboe reports them, not the whole OPRA market."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RateLimit, RetryPolicy
from pqp.market_data.providers.errors import DataFormatError, SymbolNotFoundError

CODE = "cboe_stats"
INDEX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv"
STATS_URL = "https://www.cboe.com/markets/us/options/market-statistics/daily/"
INDICES = ("VIX", "VIX9D", "VIX3M", "VVIX", "SKEW")
USER_AGENT = "PersonalQuantPlatform/1.0 (research; read-only)"
RETRY = RetryPolicy(max_attempts=3)  # 429 honours Retry-After
LIMITS = (RateLimit(calls=2, per_seconds=1),)  # self-imposed: public pages, no stated limit
FIRST_STATS_DATE = date(2019, 10, 7)
_PUSH = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')
_MARKER = '{"data":{"optionsData"'
# Cboe renamed sections over time (observed: "SPX + SPXW" until ~2026-11-06, then
# "SPX + SPXW + SPXO"); old names map to the current one so a history stays one series.
ALIASES = {"SPX + SPXW": "SPX + SPXW + SPXO"}


def _canon(name: str) -> str:
    n = name.strip().upper()
    for old, new in ALIASES.items():
        if n == old or n.startswith(old + " PUT/CALL"):
            return new + n[len(old) :]
    return n


@dataclass(frozen=True)
class IndexBar:
    index: str
    session_date: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal


@dataclass(frozen=True)
class CallPut:
    call: int
    put: int
    total: int

    @property
    def put_call(self) -> Decimal | None:
        """Exact ratio from the counts (the published ratios are rounded to 2 decimals)."""
        return (
            (Decimal(self.put) / Decimal(self.call)).quantize(Decimal("0.0001"))
            if self.call
            else None
        )


@dataclass(frozen=True)
class DailyStats:
    session_date: date
    ratios: dict[str, Decimal]  # published, e.g. "EQUITY PUT/CALL RATIO" -> 0.52
    volume: dict[str, CallPut]  # section -> counts, e.g. "EQUITY OPTIONS"
    open_interest: dict[str, CallPut]
    fetched_at: datetime
    raw_meta: dict[str, Any] = field(default_factory=dict, repr=False)

    def ratio(self, name: str) -> Decimal | None:
        return self.ratios.get(_canon(name))


def _d(v: str | None) -> Decimal | None:
    try:
        return Decimal(v) if v not in (None, "") else None
    except InvalidOperation:
        return None


def _col(row: list[str], cols: dict[str, int], key: str) -> Decimal | None:
    return _d(row[cols[key]]) if key in cols else None


def parse_index_csv(name: str, text: str) -> list[IndexBar]:
    rows = list(csv.reader(io.StringIO(text)))
    if not rows or rows[0][0].strip().upper() != "DATE":
        raise DataFormatError(CODE, f"{name}: CSV without a DATE header")
    header = [h.strip().upper() for h in rows[0]]
    if "CLOSE" in header:
        cols = {k: header.index(k) for k in ("OPEN", "HIGH", "LOW", "CLOSE")}
    elif name.upper() in header:
        cols = {"CLOSE": header.index(name.upper())}
    else:
        raise DataFormatError(CODE, f"{name}: unexpected columns {header}")
    out = []
    for r in rows[1:]:
        if not r or not r[0].strip():
            continue
        try:
            m, dd, y = r[0].strip().split("/")
            d = date(int(y), int(m), int(dd))
        except ValueError:  # also a wrong number of '/' parts
            raise DataFormatError(CODE, f"{name}: bad date {r[0]!r}") from None
        close = _d(r[cols["CLOSE"]])
        if close is None:
            continue  # a row without a close carries no information
        out.append(IndexBar(name.upper(), d, _col(r, cols, "OPEN"), _col(r, cols, "HIGH"),
                            _col(r, cols, "LOW"), close))  # fmt: skip
    return out


def _payload(html: str) -> dict[str, Any]:
    text = "".join(json.loads(m.group(1)) for m in _PUSH.finditer(html))
    i = text.find(_MARKER)
    if i < 0:
        raise DataFormatError(CODE, "daily statistics: optionsData not found in the page")
    try:
        obj, _ = json.JSONDecoder().raw_decode(text, i)
    except json.JSONDecodeError as exc:
        raise DataFormatError(CODE, f"daily statistics: bad embedded JSON ({exc.msg})") from None
    return dict(obj["data"])


def _counts(rows: Any, section: str) -> tuple[CallPut | None, CallPut | None]:
    vol = oi = None
    for r in rows or []:
        try:
            cp = CallPut(int(r["call"]), int(r["put"]), int(r["total"]))
        except (KeyError, TypeError, ValueError):
            raise DataFormatError(CODE, f"daily statistics: bad row in {section}") from None
        if r.get("name") == "VOLUME":
            vol = cp
        elif r.get("name") == "OPEN INTEREST":
            oi = cp
    return vol, oi


def parse_daily_stats(html: str, fetched_at: datetime) -> DailyStats | None:
    """None on a non-trading day (Cboe returns optionsData = null)."""
    data = _payload(html)
    od = data.get("optionsData")
    meta = {k: v for k, v in data.items() if k != "optionsData"}
    if od is None:
        return None
    try:
        day = date.fromisoformat(str(data["selectedDate"]))
    except (KeyError, ValueError):
        raise DataFormatError(CODE, "daily statistics: no selectedDate") from None
    ratios: dict[str, Decimal] = {}
    for r in od.get("ratios") or []:
        val = _d(str(r.get("value")))
        if r.get("name") and val is not None:
            ratios[_canon(str(r["name"]))] = val
    volume: dict[str, CallPut] = {}
    oi: dict[str, CallPut] = {}
    for section, rows in od.items():
        if section == "ratios":
            continue
        v, o = _counts(rows, section)
        if v is not None:
            volume[_canon(section)] = v
        if o is not None:
            oi[_canon(section)] = o
    if not ratios or "EQUITY OPTIONS" not in volume:
        raise DataFormatError(CODE, "daily statistics: expected ratios / EQUITY OPTIONS missing")
    return DailyStats(day, ratios, volume, oi, fetched_at, meta)


class CboeStatsProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 30.0) -> None:  # fmt: skip
        self._http = JsonHttpClient(
            CODE, transport=transport, timeout_s=timeout_s, retry=RETRY, limits=LIMITS,
            headers={"User-Agent": USER_AGENT}, follow_redirects=True,
        )  # fmt: skip

    async def _get(self, url: str, params: dict[str, str] | None = None) -> str:
        text, _ = await self._http.get_text(url, url.rsplit("/", 2)[-2] or url, params)
        return text

    async def index_history(self, name: str) -> list[IndexBar]:
        if name.upper() not in INDICES:
            raise SymbolNotFoundError(CODE, f"{name}: supported {INDICES}")
        return parse_index_csv(name, await self._get(INDEX_URL.format(name=name.upper())))

    async def daily_stats(self, day: date) -> DailyStats | None:
        if day < FIRST_STATS_DATE:
            raise SymbolNotFoundError(CODE, f"daily statistics start on {FIRST_STATS_DATE}")
        html = await self._get(STATS_URL, {"dt": day.isoformat()})
        return parse_daily_stats(html, datetime.now(UTC))
