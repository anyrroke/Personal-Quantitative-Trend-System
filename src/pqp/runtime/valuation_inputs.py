"""Real financial inputs for any US stock, fetched on demand (C-3 / dcf-input-v1, read-only).

One `FinancialsLoader(symbol)` call gathers, each step on its own so a failing source only
leaves its own fields missing (recorded in `notes`, never filled in):

1. SEC EDGAR ticker map -> CIK (cached 24 h); no CIK = not an SEC filer (ETF, index, foreign).
2. SEC submissions (name, SIC code) and companyfacts (10-K / 10-Q XBRL, sec-metric-map-v2).
3. Daily closes from the broker-data order (Longbridge -> IBKR -> Yahoo): price, price 1 year
   ago; SPY closes for the beta fallback.
4. FRED DGS10 (10-year Treasury yield) - the risk-free rate.
5. Beta: FMP profile (vendor estimate), else an OLS beta of weekly returns on SPY over the
   year of daily closes (flagged BETA_SELF_COMPUTED_1Y).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from pqp.core.config import Settings, get_settings
from pqp.core.enums import AssetType, StatementType, VerificationStatus
from pqp.core.financial_inputs import (
    Consensus,
    Fact,
    FinancialsBundle,
    MarketInputs,
    Quote,
    beta_from_closes,
    price_near,
)
from pqp.core.sectors import sector_etf
from pqp.market_data.providers.base import MacroRequest, StatementsRequest, SymbolRef
from pqp.runtime.broker_data import BrokerSources, broker_sources
from pqp.runtime.data_sources import _adapter, configured_names

log = logging.getLogger(__name__)
TICKER_MAP_TTL = timedelta(hours=24)
BAR_DAYS = 400
CHECK_DAYS = 10  # crosscheck-v1: closes fetched from the second price source
SUBMISSIONS_REUSE = timedelta(minutes=10)  # one filing-list fetch serves a whole valuation
ALL_STATEMENTS = (StatementType.INCOME, StatementType.BALANCE, StatementType.CASHFLOW,
                  StatementType.OTHER)  # fmt: skip


def sec_ticker(symbol: str) -> str:
    """SEC spells share classes with a dash (BRK-B)."""
    return symbol.upper().replace(".", "-")


def to_fact(f: Any) -> Fact | None:
    if f.value is None:
        return None
    return Fact(f.metric, f.period_end, float(f.value), f.published_at, f.knowledge_time,
                f.period_start, f.vendor_metric or "")  # fmt: skip


def closes(rows: Sequence[Mapping[str, Any]]) -> list[tuple[date, float]]:
    out = []
    for r in rows:
        c, t = r.get("c"), r.get("t")
        if c is None or t is None:
            continue
        out.append((datetime.fromisoformat(str(t)).date(), float(c)))
    return sorted(out)


class FinancialsLoader:
    def __init__(self, settings: Settings, names: Sequence[str],
                 bars: BrokerSources | None, clock: Any = None) -> None:  # fmt: skip
        self._clock = clock or (lambda: datetime.now(UTC))
        self._sec = (_adapter("sec_edgar")(settings, reuse_submissions=SUBMISSIONS_REUSE)
                     if settings.sec_user_agent else None)  # fmt: skip
        self._fmp = _adapter("fmp")(settings) if "fmp" in names and settings.fmp_api_key else None
        self._fred = _adapter("fred")(settings) if settings.fred_api_key else None
        # street-v1 consensus and benchmark P/Es; crosscheck-v1 second source for financials
        self._yahoo = _adapter("yahoo")(settings) if "yahoo" in names else None
        self._av = (_adapter("alphavantage_market")(settings)
                    if settings.alphavantage_api_key else None)  # fmt: skip
        self._pe: dict[str, tuple[datetime, Quote | None]] = {}
        self._bars = bars
        self._ciks: dict[str, str] = {}
        self._ciks_at: datetime | None = None
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return self._sec is not None

    async def _cik(self, symbol: str) -> str | None:
        assert self._sec is not None
        async with self._lock:
            now = self._clock()
            if self._ciks_at is None or now - self._ciks_at > TICKER_MAP_TTL:
                rows, _ = await self._sec.fetch_ticker_map()
                self._ciks = {r.ticker.upper(): r.cik for r in rows}
                self._ciks_at = now
        return self._ciks.get(sec_ticker(symbol))

    async def _closes(self, symbol: str, kind: str = "STOCK") -> tuple[list[tuple[date, float]],
                                                                      str | None]:  # fmt: skip
        if self._bars is None:
            return [], None
        for source in self._bars.sources("bars_1d", kind):
            try:
                rows = await asyncio.wait_for(
                    self._bars.bars(source, symbol, kind, "1d", BAR_DAYS), 15
                )
            except Exception as exc:
                log.info("valuation bars %s %s: %s", source, symbol, type(exc).__name__)
                continue
            if c := closes(rows):
                return c, source
        return [], None

    async def _price_checks(self, symbol: str) -> list[Quote]:
        """crosscheck-v1: the last 10 sessions' closes from every price source but the first
        one that answers (that one is the price used)."""
        if self._bars is None:
            return []
        out: list[Quote] = []
        for source in list(self._bars.sources("bars_1d", "STOCK"))[1:]:
            try:
                rows = await asyncio.wait_for(
                    self._bars.bars(source, symbol, "STOCK", "1d", CHECK_DAYS), 15
                )
            except Exception as exc:
                log.info("price check %s %s: %s", source, symbol, type(exc).__name__)
                continue
            out += [Quote(c, d, f"{source}:daily close", self._clock()) for d, c in closes(rows)]
        return out

    async def _av_income(self, symbol: str) -> list[Fact]:
        if self._av is None:
            return []
        now = self._clock()
        out: list[Fact] = []
        for r in await self._av.income_statement(symbol):
            for metric, value, tag in (("revenue", r.revenue, "totalRevenue"),
                                       ("net_income", r.net_income, "netIncome")):  # fmt: skip
                if value is not None:
                    out.append(Fact(metric, r.fiscal_date_ending, float(value), now, now, None,
                                    f"alpha_vantage:{tag}"))  # fmt: skip
        return out

    async def _consensus(self, symbol: str) -> Consensus | None:
        if self._yahoo is None:
            return None
        return cast(Consensus, await self._yahoo.analyst_consensus(symbol))

    async def _trailing_pe(self, etf: str) -> Quote | None:
        if self._yahoo is None:
            return None
        now = self._clock()
        hit = self._pe.get(etf)
        if hit is not None and now - hit[0] < TICKER_MAP_TTL:
            return hit[1]
        v = await self._yahoo.trailing_pe(etf)
        q = None if v is None else Quote(v, now.date(), f"yahoo:{etf}.trailingPE", now)
        self._pe[etf] = (now, q)
        return q

    async def _risk_free(self) -> Quote | None:
        if self._fred is None:
            return None
        today = self._clock().date()
        res = await self._fred.fetch_macro(
            MacroRequest(source_series_id="DGS10", start=today - timedelta(days=30))
        )
        obs = [o for b in res.batches for o in b.records if o.value is not None]
        if not obs:
            return None
        last = max(obs, key=lambda o: o.observation_date)
        return Quote(float(last.value or 0) / 100, last.observation_date, "fred:DGS10",
                     self._clock())  # fmt: skip

    async def _fmp_beta(self, symbol: str) -> Quote | None:
        if self._fmp is None:
            return None
        prof = await self._fmp.profile(symbol)
        if prof is None or prof.beta is None:
            return None
        return Quote(float(prof.beta), self._clock().date(), "fmp:profile.beta", self._clock())

    async def __call__(self, symbol: str) -> FinancialsBundle:
        now = self._clock()
        notes: list[str] = []
        sources: list[str] = []
        if self._sec is None:
            return FinancialsBundle(symbol, now, notes=("SEC EDGAR not configured "
                                                       "(SEC_USER_AGENT missing)",))  # fmt: skip
        cik = await self._cik(symbol)
        if cik is None:
            return FinancialsBundle(symbol, now, notes=(
                f"{symbol} is not in the SEC company ticker list (ETF, index, fund or a "
                "non-US filer): no financial statements",))  # fmt: skip

        async def safe(what: str, coro: Any) -> Any:
            try:
                return await coro
            except Exception as exc:
                notes.append(f"{what}: {type(exc).__name__}: {str(exc)[:160]}")
                return None

        ref = SymbolRef(instrument_id=0, vendor_symbol=cik, asset_type=AssetType.STOCK,
                        verification=VerificationStatus.UNVERIFIED)  # fmt: skip
        subs_t = safe("SEC submissions", self._sec.fetch_submissions(cik))
        facts_t = safe(
            "SEC companyfacts",
            self._sec.fetch_statements(
                StatementsRequest(symbol=ref, statements=ALL_STATEMENTS, quarterly=True)
            ),
        )
        bars_t = self._closes(symbol)
        spy_t = self._closes("SPY", "ETF")
        rf_t = safe("FRED DGS10", self._risk_free())
        beta_t = safe("FMP beta", self._fmp_beta(symbol))
        checks_t = safe("price cross-check", self._price_checks(symbol))
        av_t = safe("Alpha Vantage income statement", self._av_income(symbol))
        cons_t = safe("Yahoo analyst consensus", self._consensus(symbol))
        mpe_t = safe("SPY P/E", self._trailing_pe("SPY"))
        subs, facts_res, (px, px_src), (spy, _), rf, beta, checks, av, cons, mpe = (
            await asyncio.gather(subs_t, facts_t, bars_t, spy_t, rf_t, beta_t, checks_t, av_t,
                                 cons_t, mpe_t)
        )  # fmt: skip
        name = sic = sic_desc = None
        if subs is not None:
            s = subs[0]
            name, sic, sic_desc = s.name, s.sic, s.sic_description
        facts: list[Fact] = []
        if facts_res is not None:
            facts = [f for b in facts_res.batches for r in b.records if (f := to_fact(r))]
            notes += [f"SEC: {u}" for u in facts_res.unavailable]
            sources.append("sec_edgar")
        price = last_year = None
        if px:
            d, c = px[-1]
            price = Quote(c, d, f"{px_src}:daily close", now)
            if (old := price_near(px, d - timedelta(days=365))) is not None:
                last_year = Quote(old[1], old[0], f"{px_src}:daily close", now)
            sources.append(str(px_src))
        else:
            notes.append("no daily closes from Longbridge / IBKR / Yahoo")
        if rf is not None:
            sources.append("fred")
        else:
            notes.append("10-year Treasury yield (FRED DGS10) unavailable")
        if beta is None and px and spy:
            b = beta_from_closes(px, spy)
            if b is not None:
                beta = Quote(b, px[-1][0], "self-computed: weekly OLS on SPY, 1 year "
                             "(BETA_SELF_COMPUTED_1Y)", now)  # fmt: skip
        if beta is None:
            notes.append("beta unavailable (FMP profile and own regression both failed)")
        elif beta.source.startswith("fmp"):
            sources.append("fmp")
        cover = [f for f in facts if f.metric == "shares_outstanding_cover"]
        shares = max(cover, key=lambda f: (f.period_end, f.published_at)) if cover else None
        market = MarketInputs(price, last_year, rf, beta, shares)
        etf = sector_etf(sic)
        spe = await safe(f"{etf} P/E", self._trailing_pe(etf)) if etf else None
        if av:
            sources.append("alpha_vantage")
        elif self._av is None:
            notes.append("Alpha Vantage not configured: financials not cross-checked")
        if cons is not None:
            sources.append("yahoo")
        checks = [q for q in (checks or []) if q.source.split(":")[0] != str(px_src)]
        return FinancialsBundle(symbol, now, tuple(facts), market, name, cik, sic, sic_desc,
                                tuple(dict.fromkeys(sources)), tuple(notes), tuple(checks),
                                tuple(av or ()), cons, spe, mpe)  # fmt: skip


def financials_loader(env: Mapping[str, str] | None = None,
                      bars: BrokerSources | None = None) -> FinancialsLoader | None:  # fmt: skip
    """The loader when `sec_edgar` is a configured source (PQP_DATA_SOURCES), else None."""
    names = configured_names(env)
    if "sec_edgar" not in names:
        return None
    loader = FinancialsLoader(
        get_settings(), names, bars if bars is not None else broker_sources(env)
    )
    if not loader.configured:
        return None
    log.info("valuation inputs: SEC EDGAR on demand (dcf-input-v1, read-only)")
    return loader


__all__ = ["FinancialsLoader", "closes", "financials_loader", "sec_ticker", "to_fact"]
