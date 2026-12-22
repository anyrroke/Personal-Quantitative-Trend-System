"""R9-1 / R9-10: free official data sets collected by the live hub (memory only, read only).

Enabled per provider through PQP_DATA_SOURCES (treasury_fiscal, cftc_cot, worldbank, ecb, bls,
gdelt; tiingo / massive only with their keys). Each provider has its own status row, updated by
every collection: LIVE_VERIFIED (rows returned) / EMPTY_RESPONSE / RATE_LIMITED /
BLOCKED_CREDENTIALS / BLOCKED_PLAN_LIMITATION / ERROR. A failure keeps the previous rows and
marks them STALE (with their age) - nothing is fabricated or carried forward silently.
A provider with 3 consecutive failures is paused for 30 minutes (circuit breaker)."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

OFFICIAL = ("treasury_fiscal", "cftc_cot", "worldbank", "ecb", "bls", "gdelt", "tiingo",
            "massive")  # fmt: skip
MODULES: Mapping[str, str] = {
    "treasury_fiscal": "pqp.market_data.providers.treasury_fiscal:TreasuryFiscalProvider",
    "cftc_cot": "pqp.market_data.providers.cftc:CftcCotProvider",
    "worldbank": "pqp.market_data.providers.worldbank:WorldBankProvider",
    "ecb": "pqp.market_data.providers.ecb:EcbProvider",
    "bls": "pqp.market_data.providers.bls:BlsProvider",
    "gdelt": "pqp.market_data.providers.gdelt:GdeltNewsProvider",
    "tiingo": "pqp.market_data.providers.tiingo:TiingoProvider",
    "massive": "pqp.market_data.providers.massive:MassiveProvider",
}
NEEDS_SETTINGS = frozenset({"bls", "tiingo", "massive"})
KEYS: Mapping[str, str] = {"tiingo": "tiingo_api_key", "massive": "massive_api_key"}
# what each data set covers (configuration, documented in the R9 provider inventory)
CFTC_MARKETS = ("13874A", "209742")  # E-mini S&P 500, Nasdaq-100 mini (as the dataset codes them)
BLS_SERIES = ("CUUR0000SA0", "LNS14000000")  # CPI-U all items NSA, unemployment rate SA
WB_INDICATORS = ("NY.GDP.MKTP.CD", "FP.CPI.TOTL.ZG")
ECB_SERIES = (("EXR", "D.USD.EUR.SP00.A"),)
EOD_SYMBOLS = ("SPY",)
BREAKER_FAILURES = 3
BREAKER_PAUSE = timedelta(minutes=30)


def _code(exc: BaseException) -> str:
    return {"MissingCredentialsError": "BLOCKED_CREDENTIALS", "RateLimitedError": "RATE_LIMITED",
            "PermissionDeniedError": "BLOCKED_PLAN_LIMITATION",
            "AuthenticationError": "AUTHENTICATION_FAILED",
            }.get(type(exc).__name__, "ERROR")  # fmt: skip


@dataclass
class ProviderState:
    status: str = "NOT_RUN"
    checked_at: datetime | None = None
    last_success: datetime | None = None
    rows: int = 0
    latency_ms: int | None = None
    failures: int = 0
    paused_until: datetime | None = None
    detail: str = ""
    data: list[dict[str, Any]] = field(default_factory=list)


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return str(v)  # Decimal / enums: exact text, never rounded


def _rows(obj: Any) -> list[dict[str, Any]]:
    out = []
    for r in obj:
        d = {k: getattr(r, k) for k in getattr(r, "__dataclass_fields__", {})}
        out.append(_jsonable(d))
    return out


class OfficialDataCollector:
    def __init__(self, names: list[str], settings: Any, *,
                 clock: Callable[[], datetime] | None = None,
                 factory: Callable[[str], Any] | None = None) -> None:  # fmt: skip
        self.names = [n for n in names if n in OFFICIAL]
        self.settings = settings
        self.clock = clock or (lambda: datetime.now(UTC))
        self._factory = factory or self._build
        self.state: dict[str, ProviderState] = {n: ProviderState() for n in self.names}
        self._providers: dict[str, Any] = {}

    def _build(self, name: str) -> Any:
        module, _, cls = MODULES[name].partition(":")
        c = getattr(importlib.import_module(module), cls)
        return c(self.settings) if name in NEEDS_SETTINGS else c()

    def _provider(self, name: str) -> Any:
        if name not in self._providers:
            self._providers[name] = self._factory(name)
        return self._providers[name]

    async def _fetch(self, name: str, p: Any) -> list[dict[str, Any]]:
        today = self.clock().date()
        if name == "treasury_fiscal":
            return (_rows(await p.debt_to_penny(today - timedelta(days=45)))
                    + _rows(await p.avg_interest_rates(today - timedelta(days=95))))  # fmt: skip
        if name == "cftc_cot":
            return _rows(await p.legacy_futures(CFTC_MARKETS, 12))
        if name == "worldbank":
            out = []
            for ind in WB_INDICATORS:
                out += _rows(await p.indicator("USA", ind, today.year - 10, today.year))
            return out
        if name == "ecb":
            out = []
            for flow, key in ECB_SERIES:
                out += _rows(await p.series(flow, key, (today - timedelta(days=60)).isoformat()))
            return out
        if name == "bls":
            return _rows(await p.series(list(BLS_SERIES), today.year - 1, today.year))
        if name == "gdelt":
            batch = await p.fetch_latest(50)
            return [_jsonable({"headline": a.headline, "url": a.article_url,
                               "domain": a.source_name, "language": a.language,
                               "seen_at": a.raw_metadata.get("seen_at"),
                               "published_at": None}) for a in batch.articles]  # fmt: skip
        if name == "tiingo":
            return _rows(await p.eod(EOD_SYMBOLS[0], today - timedelta(days=10), today))
        if name == "massive":
            return _rows(await p.daily(EOD_SYMBOLS[0], today - timedelta(days=10), today))
        return []

    async def collect(self) -> None:
        for name in self.names:
            st = self.state[name]
            now = self.clock()
            if st.paused_until is not None and now < st.paused_until:
                st.status, st.checked_at = "CIRCUIT_OPEN", now
                continue
            key = KEYS.get(name)
            if key and not _has(self.settings, key):
                st.status, st.checked_at = "BLOCKED_CREDENTIALS", now
                st.detail = f"empty: {key.upper()}"
                continue
            t0 = now
            try:
                rows = await self._fetch(name, self._provider(name))
            except Exception as exc:  # per provider; previous rows kept and marked stale
                st.failures += 1
                st.status = _code(exc)
                st.detail = f"{type(exc).__name__}: {str(exc)[:160]}"
                if st.failures >= BREAKER_FAILURES:
                    st.paused_until = self.clock() + BREAKER_PAUSE
                st.checked_at = self.clock()
                continue
            st.latency_ms = int((self.clock() - t0).total_seconds() * 1000)
            st.checked_at = self.clock()
            st.failures, st.paused_until = 0, None
            if not rows:
                st.status, st.detail = "EMPTY_RESPONSE", "HTTP success without rows"
                continue
            st.status, st.detail, st.rows = "LIVE_VERIFIED", "", len(rows)
            st.last_success, st.data = st.checked_at, rows

    def statuses(self) -> dict[str, dict[str, Any]]:
        now = self.clock()
        out = {}
        for n, s in self.state.items():
            age = (now - s.last_success).total_seconds() if s.last_success else None
            out[n] = {"status": s.status, "checked_at": _jsonable(s.checked_at),
                      "last_success": _jsonable(s.last_success), "rows": s.rows,
                      "latency_ms": s.latency_ms, "consecutive_failures": s.failures,
                      "paused_until": _jsonable(s.paused_until), "detail": s.detail,
                      "data_age_s": age,
                      "stale": (s.status != "LIVE_VERIFIED"
                                and s.last_success is not None)}  # fmt: skip
        return out

    def snapshot(self, limit: int = 60) -> dict[str, Any]:
        return {"providers": self.statuses(),
                "data": {n: s.data[:limit] for n, s in self.state.items()}}  # fmt: skip


def _has(settings: Any, name: str) -> bool:
    v: Any = getattr(settings, name, None)
    raw = v.get_secret_value() if v is not None and hasattr(v, "get_secret_value") else v
    return bool(raw)
