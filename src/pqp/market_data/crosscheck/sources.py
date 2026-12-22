"""Load the participating providers and turn their answers into one shape.

Each adapter is named by a "module:Class" string and imported only when used, so a broken or
unconfigured vendor cannot stop the others. A source without a key is reported as NO_KEY and no
request is sent for it."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.providers.errors import NotSupportedError, ProviderError

NY = ZoneInfo("America/New_York")
FIELDS = ("open", "high", "low", "close", "volume")


@dataclass(frozen=True)
class SourceSpec:
    name: str
    adapter: str
    daily: str | None  # method (symbol, start, end) -> bars, or None
    quote: str | None  # method (symbol) -> quote, or None
    adjustment: str = "unknown"  # default when the bar does not say
    volume_basis: str = "consolidated"


SOURCES: tuple[SourceSpec, ...] = (
    SourceSpec("tradier", "pqp.market_data.providers.tradier:TradierProvider",
               "daily_bars", "quote"),
    SourceSpec("alpha_vantage",
               "pqp.market_data.providers.alphavantage_market:AlphaVantageMarketProvider",
               "daily_bars", "quote", "raw"),
    SourceSpec("twelvedata", "pqp.market_data.providers.twelvedata:TwelveDataProvider",
               "daily_bars", "quote", "split"),
    SourceSpec("finnhub", "pqp.market_data.providers.finnhub:FinnhubProvider", None, "quote"),
    SourceSpec("fmp", "pqp.market_data.providers.fmp:FmpProvider", "daily_bars", "quote",
               "split"),
    SourceSpec("alpaca", "pqp.market_data.providers.alpaca:AlpacaProvider", "daily_bars",
               "quote", "split"),
    SourceSpec("massive", "pqp.market_data.providers.massive:MassiveProvider", "daily", None,
               "split"),
    SourceSpec("tiingo", "pqp.market_data.providers.tiingo:TiingoProvider", "eod", None, "raw"),
)  # fmt: skip
BY_NAME = {s.name: s for s in SOURCES}


class SourceStatus(StrEnum):
    OK = "OK"
    NO_KEY = "NO_KEY"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    ERROR = "ERROR"


@dataclass(frozen=True)
class DailyObs:
    source: str
    symbol: str
    session_date: date
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    volume: Decimal | None
    adjustment: str
    volume_basis: str


@dataclass(frozen=True)
class QuoteObs:
    source: str
    symbol: str
    price: Decimal | None
    as_of: datetime | None
    delayed: bool | None


@dataclass
class SourceResult:
    source: str
    status: SourceStatus
    detail: str = ""
    daily: list[DailyObs] = field(default_factory=list)
    quotes: list[QuoteObs] = field(default_factory=list)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def normalize_bar(spec: SourceSpec, symbol: str, bar: Any) -> DailyObs:
    d = _get(bar, "session_date")
    if d is None:  # Massive: bar start as a UTC datetime -> New York session date
        start = _get(bar, "start")
        d = start.astimezone(NY).date() if isinstance(start, datetime) else None
    if not isinstance(d, date):
        raise ValueError(f"{spec.name}: bar without a session date")
    vals = {f: _get(bar, f) for f in FIELDS}
    return DailyObs(spec.name, symbol, d, **vals,
                    adjustment=_get(bar, "adjustment") or spec.adjustment,
                    volume_basis=_get(bar, "volume_basis") or spec.volume_basis)  # fmt: skip


def normalize_quote(spec: SourceSpec, symbol: str, q: Any) -> QuoteObs | None:
    if q is None:
        return None
    if isinstance(q, dict):  # FMP /quote: price, timestamp (epoch s)
        ts = q.get("timestamp")
        as_of = datetime.fromtimestamp(int(ts), UTC) if ts else None
        return QuoteObs(spec.name, symbol, q.get("price"), as_of, None)
    return QuoteObs(spec.name, symbol, _get(q, "price"), _get(q, "as_of"), _get(q, "delayed"))


Factory = Callable[[SourceSpec, Settings], Any]


def default_factory(spec: SourceSpec, settings: Settings) -> Any:
    module_name, _, cls_name = spec.adapter.partition(":")
    return getattr(importlib.import_module(module_name), cls_name)(settings)


def _classify(exc: Exception) -> tuple[SourceStatus, str]:
    if isinstance(exc, MissingCredentialsError):
        return SourceStatus.NO_KEY, f"set {', '.join(exc.env_vars)}"
    if isinstance(exc, NotSupportedError):
        return SourceStatus.NOT_SUPPORTED, str(exc)
    if isinstance(exc, ProviderError):
        return SourceStatus.ERROR, f"{type(exc).__name__}: {exc}"
    return SourceStatus.ERROR, f"{type(exc).__name__}: {str(exc)[:200]}"


def _pick(names: Sequence[str] | None) -> list[SourceSpec]:
    if not names:
        return list(SOURCES)
    unknown = [n for n in names if n not in BY_NAME]
    if unknown:
        raise ValueError(f"unknown sources {unknown}; known: {sorted(BY_NAME)}")
    return [BY_NAME[n] for n in names]


async def _one_daily(spec: SourceSpec, settings: Settings, factory: Factory,
                     symbols: Sequence[str], start: date, end: date) -> SourceResult:  # fmt: skip
    if spec.daily is None:
        return SourceResult(spec.name, SourceStatus.NOT_SUPPORTED, "no daily bars on this plan")
    res = SourceResult(spec.name, SourceStatus.OK)
    try:
        provider = factory(spec, settings)
        for sym in symbols:  # sequential per source: respects its own rate limit
            bars = await getattr(provider, spec.daily)(sym, start, end)
            res.daily += [o for o in (normalize_bar(spec, sym, b) for b in bars)
                          if start <= o.session_date <= end]  # fmt: skip
    except Exception as exc:
        res.status, res.detail = _classify(exc)
    return res


async def _one_quotes(spec: SourceSpec, settings: Settings, factory: Factory,
                      symbols: Sequence[str]) -> SourceResult:  # fmt: skip
    if spec.quote is None:
        return SourceResult(spec.name, SourceStatus.NOT_SUPPORTED, "no quote endpoint used")
    res = SourceResult(spec.name, SourceStatus.OK)
    try:
        provider = factory(spec, settings)
        for sym in symbols:
            q = normalize_quote(spec, sym, await getattr(provider, spec.quote)(sym))
            if q is not None:
                res.quotes.append(q)
    except Exception as exc:
        res.status, res.detail = _classify(exc)
    return res


async def fetch_daily(settings: Settings, symbols: Sequence[str], start: date, end: date,
                      sources: Sequence[str] | None = None,
                      factory: Factory = default_factory) -> list[SourceResult]:  # fmt: skip
    specs = _pick(sources)
    return list(
        await asyncio.gather(
            *(_one_daily(s, settings, factory, symbols, start, end) for s in specs)
        )
    )


async def fetch_quotes(settings: Settings, symbols: Sequence[str],
                       sources: Sequence[str] | None = None,
                       factory: Factory = default_factory) -> list[SourceResult]:  # fmt: skip
    specs = _pick(sources)
    return list(await asyncio.gather(*(_one_quotes(s, settings, factory, symbols) for s in specs)))
