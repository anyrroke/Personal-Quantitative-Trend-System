"""ETF factor risk service (factor-risk-etf-v1, docs/project/factor-risk-model-design.md).

Collects split + dividend adjusted daily closes for the 17 factor ETFs and the portfolio's stocks
through an injected loader (runtime: the hub's Yahoo bar source), caches them in memory for 24
hours and runs pqp.riskmodel.etf_model. Nothing is fabricated: a symbol the loader cannot serve
is named in `unavailable` and left out. Research only - always UNVERIFIED, never an order."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from pqp.riskmodel import etf_model, ff_model, pca_model
from pqp.services.errors import InvalidRequestError
from pqp.services.result import ContractStatus, ServiceResult, Trust, not_configured, unique
from pqp.services.shapes import JSON

log = logging.getLogger(__name__)

Clock = Callable[[], datetime]
# symbol -> ({date: adjusted close}, source label); raises on vendor failure
Prices = dict[str, Mapping[date, float]]
ClosesLoader = Callable[[str], Awaitable[tuple[Mapping[date, float], str]]]
# () -> ({date: {factor: decimal return}}, source label); raises on vendor failure
FFLoader = Callable[[], Awaitable[tuple[Mapping[date, Mapping[str, float]], str]]]

CACHE_TTL = timedelta(hours=24)
MAX_SYMBOLS = 30
CONCURRENCY = 4
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
NOT_CONFIGURED = "FACTOR_RISK_DATA_NOT_CONFIGURED"
HYPOTHETICAL = "HYPOTHETICAL_PORTFOLIO"
FF_NOT_CONFIGURED = "FAMA_FRENCH_DATA_NOT_CONFIGURED"


@dataclass
class _Cached:
    closes: Mapping[date, float]
    source: str
    fetched_at: datetime


def parse_portfolio(symbols: str | None, weights: str | None,
                    default: Sequence[str]) -> tuple[dict[str, float], bool]:  # fmt: skip
    """`symbols`="AAPL,MSFT", `weights`="2,1" (optional; equal when omitted). Returns the raw
    positive weights and whether the default (hypothetical) portfolio was used."""
    if not symbols:
        if weights:
            raise InvalidRequestError("weights given without symbols")
        if not default:
            raise InvalidRequestError("no symbols given and no default portfolio configured")
        return {s: 1.0 for s in default}, True
    syms = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    if not syms or len(syms) > MAX_SYMBOLS:
        raise InvalidRequestError(f"between 1 and {MAX_SYMBOLS} symbols required")
    bad = [s for s in syms if not SYMBOL_RE.match(s)]
    if bad:
        raise InvalidRequestError(f"invalid symbols: {', '.join(bad)}")
    if len(set(syms)) != len(syms):
        raise InvalidRequestError("duplicate symbols")
    if weights is None or not weights.strip():
        return {s: 1.0 for s in syms}, False
    try:
        ws = [float(w) for w in weights.split(",")]
    except ValueError as exc:
        raise InvalidRequestError("weights must be numbers") from exc
    if len(ws) != len(syms) or any(not (w > 0) or w == float("inf") for w in ws):
        raise InvalidRequestError("one positive weight per symbol required")
    return dict(zip(syms, ws, strict=True)), False


class FactorRiskService:
    def __init__(self, clock: Clock, loader: ClosesLoader | None = None,
                 default_symbols: Sequence[str] = (),
                 ff_loader: FFLoader | None = None) -> None:  # fmt: skip
        self._clock, self._loader, self._ff_loader = clock, loader, ff_loader
        self._ff: tuple[Mapping[date, Mapping[str, float]], str, datetime] | None = None
        self._default = tuple(default_symbols)
        self._cache: dict[str, _Cached] = {}
        self._lock = asyncio.Lock()

    async def _closes(self, symbols: Sequence[str]) -> tuple[Prices, tuple[str, ...], list[str]]:
        assert self._loader is not None
        loader = self._loader
        now = self._clock()
        out: Prices = {}
        sources: list[str] = []
        unavailable: list[str] = []
        stale = now - CACHE_TTL
        todo = [s for s in symbols if s not in self._cache or self._cache[s].fetched_at <= stale]
        sem = asyncio.Semaphore(CONCURRENCY)

        async def one(sym: str) -> None:
            async with sem:
                try:
                    closes, source = await loader(sym)
                except Exception as exc:  # vendor errors carry no secrets
                    log.warning("factor risk: %s unavailable (%s)", sym, type(exc).__name__)
                    return
                if closes:
                    self._cache[sym] = _Cached(dict(closes), source, now)

        async with self._lock:
            await asyncio.gather(*(one(s) for s in todo))
        for s in symbols:
            c = self._cache.get(s)
            if c is None:
                unavailable.append(s)
            else:
                out[s] = c.closes
                sources.append(c.source)
        return out, unique(sources), unavailable

    async def factor_model(self, symbols: str | None = None,
                           weights: str | None = None) -> ServiceResult[JSON]:  # fmt: skip
        t = self._clock()
        raw, hypothetical = parse_portfolio(symbols, weights, self._default)
        if self._loader is None:
            return not_configured(t, NOT_CONFIGURED, trust=Trust.UNVERIFIED)
        wanted = list(dict.fromkeys([*etf_model.FACTOR_ETFS, *raw]))
        prices, sources, unavailable = await self._closes(wanted)
        value = etf_model.analyse(prices, raw, t.date())
        value["portfolio"] = {"symbols": list(raw), "hypothetical": hypothetical,
                              "unavailable": [s for s in unavailable if s in raw]}  # fmt: skip
        value["unavailable_factor_etfs"] = [s for s in unavailable if s in etf_model.FACTOR_ETFS]
        flags = [*value.get("flags", []), "UNOFFICIAL_MARKET_DATA", "PARAMETERS_UNVALIDATED"]
        if hypothetical:
            flags.append(HYPOTHETICAL)
        status = (ContractStatus.INSUFFICIENT_DATA if value["status"] == "INSUFFICIENT_DATA"
                  else ContractStatus.PARTIAL)  # fmt: skip
        return ServiceResult(status, value, Trust.UNVERIFIED, t, None, sources,
                             tuple(dict.fromkeys(flags)))  # fmt: skip

    async def _ff_data(self) -> tuple[Mapping[date, Mapping[str, float]], str] | None:
        assert self._ff_loader is not None
        now = self._clock()
        if self._ff is not None and now - self._ff[2] < CACHE_TTL:
            return self._ff[0], self._ff[1]
        try:
            data, source = await self._ff_loader()
        except Exception as exc:  # vendor errors carry no secrets
            log.warning("fama-french data unavailable (%s)", type(exc).__name__)
            return (self._ff[0], self._ff[1]) if self._ff is not None else None
        if data:
            self._ff = (data, source, now)
        return (self._ff[0], self._ff[1]) if self._ff is not None else None

    async def fama_french(self, symbols: str | None = None,
                          weights: str | None = None) -> ServiceResult[JSON]:  # fmt: skip
        """factor-risk-ff-v1 for the portfolio, plus its cross-check against the ETF model run
        on the same cached prices."""
        t = self._clock()
        raw, hypothetical = parse_portfolio(symbols, weights, self._default)
        if self._loader is None or self._ff_loader is None:
            return not_configured(t, FF_NOT_CONFIGURED, trust=Trust.UNVERIFIED)
        ff = await self._ff_data()
        wanted = list(dict.fromkeys([*etf_model.FACTOR_ETFS, *raw]))
        prices, sources, unavailable = await self._closes(wanted)
        flags: list[str] = []
        if ff is None:
            value: dict[str, Any] = {
                "status": "INSUFFICIENT_DATA", "rule_version": ff_model.RULE_VERSION,
                "flags": ["FF_DATA_UNAVAILABLE"],
            }  # fmt: skip
            ff_source: tuple[str, ...] = ()
        else:
            value = ff_model.analyse(prices, ff[0], raw, t.date())
            ff_source = (ff[1],)
            etf = etf_model.analyse(prices, raw, t.date())
            check = ff_model.cross_check(etf, value)
            value["cross_check"] = check
            flags.extend(check["flags"])
        value["portfolio"] = {"symbols": list(raw), "hypothetical": hypothetical,
                              "unavailable": [s for s in unavailable if s in raw]}  # fmt: skip
        flags = [*value.get("flags", []), *flags, "UNOFFICIAL_MARKET_DATA",
                 "PARAMETERS_UNVALIDATED"]  # fmt: skip
        if hypothetical:
            flags.append(HYPOTHETICAL)
        status = (ContractStatus.INSUFFICIENT_DATA if value["status"] == "INSUFFICIENT_DATA"
                  else ContractStatus.PARTIAL)  # fmt: skip
        all_sources = unique([*ff_source, *sources])
        return ServiceResult(status, value, Trust.UNVERIFIED, t, None, all_sources,
                             tuple(dict.fromkeys(flags)))  # fmt: skip

    async def pca(self, symbols: str | None = None,
                  weights: str | None = None) -> ServiceResult[JSON]:  # fmt: skip
        """factor-risk-pca-v1 for the portfolio, plus a side-by-side of the ETF, Fama-French (when
        its data is configured and available) and PCA models on the same cached prices."""
        t = self._clock()
        raw, hypothetical = parse_portfolio(symbols, weights, self._default)
        if self._loader is None:
            return not_configured(t, NOT_CONFIGURED, trust=Trust.UNVERIFIED)
        wanted = list(dict.fromkeys([*etf_model.FACTOR_ETFS, *raw]))
        prices, sources, unavailable = await self._closes(wanted)
        value = pca_model.analyse(prices, raw, t.date())
        reports: dict[str, Any] = {"etf": etf_model.analyse(prices, raw, t.date())}
        ff_source: tuple[str, ...] = ()
        if self._ff_loader is not None:
            ff = await self._ff_data()
            if ff is not None:
                reports["ff"] = ff_model.analyse(prices, ff[0], raw, t.date())
                ff_source = (ff[1],)
        reports["pca"] = value
        comparison = pca_model.compare(reports)
        value["comparison"] = comparison
        value["portfolio"] = {"symbols": list(raw), "hypothetical": hypothetical,
                              "unavailable": [s for s in unavailable if s in raw]}  # fmt: skip
        flags = [*value.get("flags", []), *comparison["flags"], "UNOFFICIAL_MARKET_DATA",
                 "PARAMETERS_UNVALIDATED"]  # fmt: skip
        if hypothetical:
            flags.append(HYPOTHETICAL)
        status = (ContractStatus.INSUFFICIENT_DATA if value["status"] == "INSUFFICIENT_DATA"
                  else ContractStatus.PARTIAL)  # fmt: skip
        all_sources = unique([*sources, *ff_source])
        return ServiceResult(status, value, Trust.UNVERIFIED, t, None, all_sources,
                             tuple(dict.fromkeys(flags)))  # fmt: skip


__all__ = ["FFLoader", "FactorRiskService", "parse_portfolio"]
