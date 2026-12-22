"""Financial Modeling Prep (FMP) - `stable` REST API, key required (Phase 3C-R2, 2026-12-12).

Endpoints (https://site.financialmodelingprep.com/developer/docs/stable): profile,
income-statement, balance-sheet-statement, cash-flow-statement, key-metrics, ratios,
earnings-calendar, analyst-estimates, news/stock, news/general-latest. Which of them the
configured plan may call is NOT assumed: `verify()` probes each and reports per endpoint
(LIVE_VERIFIED / BLOCKED_CREDENTIALS / BLOCKED_PERMISSION / ...). Errors: 401 -> credentials,
402 / 403 -> plan permission, 429 -> rate limit (JsonHttpClient mapping).

Point in time: statements keep `date` (period end), `filingDate` and `acceptedDate`; FMP gives
these WITHOUT a zone, so they are stored as naive text and flagged ZONE_UNSPECIFIED - the
engine never invents a zone. Values stay Decimal. Without FMP_API_KEY nothing is sent."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.news.models import (
    NewsArticle,
    NewsBatch,
    NewsCapabilities,
    NewsHealth,
    NewsProviderBase,
    NewsTimeBasis,
)
from pqp.market_data.providers.base import RawEnvelope
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    PermissionDeniedError,
    ProviderError,
    RateLimitedError,
)

CODE = "fmp"
NAIVE = NewsTimeBasis.PROVIDER_NAIVE_ASSUMED
BASE = "https://financialmodelingprep.com/stable"
STATEMENTS = {"income": "income-statement", "balance": "balance-sheet-statement",
              "cashflow": "cash-flow-statement"}  # fmt: skip
META_FIELDS = frozenset({"date", "symbol", "reportedCurrency", "cik", "filingDate", "acceptedDate",
                         "fiscalYear", "period", "link", "finalLink", "calendarYear"})  # fmt: skip
PROBES: Mapping[str, tuple[str, dict[str, Any]]] = {
    "profile": ("profile", {"symbol": "AAPL"}),
    "income_statement": ("income-statement", {"symbol": "AAPL", "limit": 1}),
    "balance_sheet": ("balance-sheet-statement", {"symbol": "AAPL", "limit": 1}),
    "cash_flow": ("cash-flow-statement", {"symbol": "AAPL", "limit": 1}),
    "key_metrics": ("key-metrics", {"symbol": "AAPL", "limit": 1}),
    "ratios": ("ratios", {"symbol": "AAPL", "limit": 1}),
    "earnings_calendar": ("earnings-calendar", {}),
    "analyst_estimates": ("analyst-estimates", {"symbol": "AAPL", "period": "annual", "limit": 1}),
    "news_stock": ("news/stock", {"symbols": "AAPL", "limit": 1}),
}


def _dec(v: Any) -> Decimal | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        d = Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _date(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class StatementRecord:
    """One reported period of one statement, as FMP delivered it (values Decimal or None)."""

    symbol: str
    statement: str  # income / balance / cashflow / key_metrics / ratios
    period_end: date | None
    period: str | None  # FY / Q1..Q4
    fiscal_year: str | None
    reported_currency: str | None
    filing_date: date | None
    accepted_at_naive: str | None  # zone NOT specified by FMP: kept as text, never converted
    values: Mapping[str, Decimal | None]
    flags: tuple[str, ...] = ("ZONE_UNSPECIFIED",)
    raw: RawEnvelope | None = field(default=None, repr=False)


@dataclass(frozen=True)
class CompanyProfile:
    symbol: str
    name: str | None
    exchange: str | None
    currency: str | None
    sector: str | None
    industry: str | None
    country: str | None
    cik: str | None
    is_etf: bool | None
    description: str | None
    website: str | None
    raw: RawEnvelope | None = field(default=None, repr=False)
    market_cap: Decimal | None = None  # profile's marketCap (as delivered; LIVE_VERIFIED)
    beta: Decimal | None = None  # profile's beta as delivered (vendor's own estimate)


def parse_statements(symbol: str, statement: str, payload: Any,
                     raw: RawEnvelope | None = None) -> list[StatementRecord]:  # fmt: skip
    if not isinstance(payload, list):
        raise DataFormatError(CODE, f"{statement}: expected a list")
    out = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        values = {k: _dec(v) for k, v in row.items() if k not in META_FIELDS
                  and (isinstance(v, (int, float)) and not isinstance(v, bool))}  # fmt: skip
        out.append(StatementRecord(
            symbol=str(row.get("symbol") or symbol), statement=statement,
            period_end=_date(row.get("date")), period=row.get("period"),
            fiscal_year=str(row.get("fiscalYear") or row.get("calendarYear") or "") or None,
            reported_currency=row.get("reportedCurrency"), filing_date=_date(row.get("filingDate")),
            accepted_at_naive=row.get("acceptedDate"), values=values, raw=raw))  # fmt: skip
    return out


def parse_news(payload: Any, fetched_at: datetime, provider: str = "fmp_news") -> list[NewsArticle]:
    if not isinstance(payload, list):
        raise DataFormatError(CODE, "news: expected a list")
    out = []
    for item in payload:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        url = item.get("url")
        published = None
        raw_time = item.get("publishedDate")
        if isinstance(raw_time, str):
            try:  # FMP gives no zone: UTC is ASSUMED for ordering only, flagged
                # PROVIDER_NAIVE_ASSUMED -> quality SUSPECT / TIME_ZONE_ASSUMED
                naive = datetime.fromisoformat(raw_time)
                published = naive.replace(tzinfo=UTC) if naive.tzinfo is None else naive
            except ValueError:
                published = None
        out.append(NewsArticle(
            provider=provider,
            provider_article_id=hashlib.sha256(str(url or item["title"]).encode()).hexdigest()[:32],
            headline=str(item["title"]).strip(), summary=item.get("text"), article_url=url,
            source_name=item.get("publisher") or item.get("site"), author=None,
            published_at=published, updated_at=None, fetched_at=fetched_at,
            related_symbols=tuple(s for s in str(item.get("symbol") or "").split(",") if s),
            time_basis=NAIVE if published else NewsTimeBasis.MISSING,
            raw_metadata={"publishedDate_as_delivered": raw_time, "site": item.get("site")},
        ))  # fmt: skip
    return out


class FmpProvider:
    code = CODE

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, secret_params=("apikey",))

    def _key(self) -> str:
        k = self.settings.fmp_api_key
        if k is None or not k.get_secret_value():
            raise MissingCredentialsError("FMP", ["FMP_API_KEY"])
        return k.get_secret_value()

    async def _get(self, path: str, params: Mapping[str, Any]) -> tuple[Any, RawEnvelope]:
        key = self._key()  # before any request
        payload, raw = await self._http.get_json(f"{BASE}/{path}", path, {**params, "apikey": key})
        if isinstance(payload, dict) and ("Error Message" in payload or "message" in payload):
            msg = str(payload.get("Error Message") or payload.get("message"))[:200]
            if "limit" in msg.lower():
                raise RateLimitedError(CODE, f"{path}: {msg}")
            if "invalid api key" in msg.lower():
                raise AuthenticationError(CODE, f"{path}: API key rejected")
            raise PermissionDeniedError(CODE, f"{path}: {msg}")
        return payload, raw

    async def quote(self, symbol: str) -> dict[str, Any] | None:
        """/quote (LIVE_VERIFIED 2026-12-19): price, marketCap, timestamp (epoch seconds)."""
        payload, _ = await self._get("quote", {"symbol": symbol})
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            return None
        return dict(payload[0])

    async def profile(self, symbol: str) -> CompanyProfile | None:
        payload, raw = await self._get("profile", {"symbol": symbol})
        if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
            return None
        p = payload[0]
        g = p.get
        return CompanyProfile(symbol, g("companyName"), g("exchange"), g("currency"), g("sector"),
                              g("industry"), g("country"), g("cik"), g("isEtf"),
                              g("description"), g("website"), raw,
                              _dec(g("marketCap")), _dec(g("beta")))  # fmt: skip

    async def statements(self, symbol: str, statement: str, period: str = "annual",
                         limit: int = 5) -> list[StatementRecord]:  # fmt: skip
        path = STATEMENTS.get(statement) or {"key_metrics": "key-metrics",
                                              "ratios": "ratios"}.get(statement)  # fmt: skip
        if path is None:
            raise ValueError(f"unknown statement {statement!r}")
        payload, raw = await self._get(path, {"symbol": symbol, "period": period, "limit": limit})
        return parse_statements(symbol, statement, payload, raw)

    async def earnings_calendar(self, start: date, end: date) -> list[dict[str, Any]]:
        window = {"from": start.isoformat(), "to": end.isoformat()}
        payload, _ = await self._get("earnings-calendar", window)
        return [r for r in payload if isinstance(r, dict)] if isinstance(payload, list) else []

    async def analyst_estimates(self, symbol: str, period: str = "annual") -> list[dict[str, Any]]:
        payload, _ = await self._get("analyst-estimates", {"symbol": symbol, "period": period})
        return [r for r in payload if isinstance(r, dict)] if isinstance(payload, list) else []

    async def daily_bars(self, symbol: str, start: date, end: date) -> list[dict[str, Any]]:
        """/historical-price-eod/full (2026-12-19, from the docs; not yet LIVE_VERIFIED): list of
        {date, open, high, low, close, volume, ...}, newest first, split-adjusted. Rows are
        returned oldest first with keys session_date (date), open..volume (Decimal | None),
        adjustment="split", volume_basis="consolidated"."""
        payload, _ = await self._get(
            "historical-price-eod/full",
            {"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()},
        )
        if not isinstance(payload, list):
            raise DataFormatError(CODE, f"{symbol}: EOD history is not a list")
        out = []
        for r in payload:
            try:
                d = date.fromisoformat(str(r["date"])[:10])
            except (KeyError, ValueError):
                raise DataFormatError(CODE, f"{symbol}: EOD row without a date") from None
            out.append({"session_date": d, "adjustment": "split", "volume_basis": "consolidated",
                        **{k: (Decimal(str(r[k])) if r.get(k) is not None else None)
                           for k in ("open", "high", "low", "close", "volume")}})  # fmt: skip
        return sorted(out, key=lambda b: b["session_date"])

    async def verify(self) -> dict[str, str]:
        """Per endpoint: what THIS key may call. Nothing is sent without a key."""
        if not self.settings.fmp_api_key or not self.settings.fmp_api_key.get_secret_value():
            return {name: "BLOCKED_CREDENTIALS" for name in PROBES}
        out: dict[str, str] = {}
        for name, (path, params) in PROBES.items():
            try:
                await self._get(path, params)
                out[name] = "LIVE_VERIFIED"
            except AuthenticationError:
                out[name] = "BLOCKED_CREDENTIALS"
            except PermissionDeniedError:
                out[name] = "BLOCKED_PERMISSION"
            except RateLimitedError:
                out[name] = "RATE_LIMITED"
            except ProviderError as exc:
                out[name] = f"ERROR:{type(exc).__name__}"
        return out


class FmpNewsProvider(NewsProviderBase):
    code = "fmp_news"
    capabilities = NewsCapabilities(
        provider="fmp_news", official_api=True, symbol_filter=True, topic_filter=False,
        market_wide=True, historical=True, summary=True, full_text=False, sentiment=False,
        publication_time="PROVIDER_NAIVE_ASSUMED", max_symbols_per_request=20,
        basis="DOCUMENTED", notes="news endpoints depend on the FMP plan")  # fmt: skip

    def __init__(self, fmp: FmpProvider) -> None:
        self._fmp = fmp

    async def _query(self, path: str, request: dict[str, Any]) -> NewsBatch:
        now = self._fmp._clock()
        payload, _ = await self._fmp._get(path, request)
        return NewsBatch(self.code, tuple(parse_news(payload, now)), now, dict(request))

    async def fetch_news(self, symbols: Sequence[str], limit: int = 50) -> NewsBatch:
        if symbols:
            return await self._query("news/stock", {"symbols": ",".join(symbols[:20]),
                                                    "limit": limit})  # fmt: skip
        return await self._query("news/general-latest", {"limit": limit})

    async def fetch_historical(self, symbols: Sequence[str], start: datetime, end: datetime,
                               limit: int = 50) -> NewsBatch:  # fmt: skip
        if start.tzinfo is None or end.tzinfo is None or start >= end:
            raise ValueError("historical window must be aware datetimes with start < end")
        request: dict[str, Any] = {
            "from": start.astimezone(UTC).date().isoformat(),
            "to": end.astimezone(UTC).date().isoformat(),
            "limit": limit,
        }
        if symbols:
            request["symbols"] = ",".join(symbols[:20])
            return await self._query("news/stock", request)
        return await self._query("news/general-latest", request)

    async def verify(self) -> NewsHealth:
        now = self._fmp._clock()
        try:
            batch = await self.fetch_news(["AAPL"], 3)
        except MissingCredentialsError:
            return NewsHealth(self.code, "BLOCKED_CREDENTIALS", now, "FMP_API_KEY is empty")
        except AuthenticationError:
            return NewsHealth(self.code, "BLOCKED_CREDENTIALS", now, "API key rejected")
        except PermissionDeniedError as exc:
            return NewsHealth(self.code, "BLOCKED_PERMISSION", now, str(exc)[:200])
        except ProviderError as exc:
            return NewsHealth(self.code, "ERROR", now, type(exc).__name__)
        return NewsHealth(self.code, "LIVE_VERIFIED", now, "news/stock", items=len(batch.articles))
