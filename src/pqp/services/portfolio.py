"""Portfolio & risk service (Phase 8). Holdings are user-supplied (stored or in the request);
market data come from the price repository with finality derived from the trading calendar
(RR-06). Suggestions only - nothing places, changes or cancels orders."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.portfolio.contract import Holding, InstrumentData, PortfolioInput
from pqp.portfolio.report import PortfolioReport, build_portfolio_report
from pqp.portfolio.sizing import SizingRequest, suggest
from pqp.portfolio.types import Trust as P8Trust
from pqp.services.bars import MarketDataAccess, to_price_points
from pqp.services.repositories import HoldingRecord, HoldingsRecord, HoldingsRepository
from pqp.services.result import (
    ContractStatus,
    ServiceResult,
    Trust,
    no_data,
    not_configured,
    unique,
    worst_of,
)
from pqp.services.shapes import JSON, level_name, num
from pqp.services.status_map import map_status, map_trust
from pqp.services.timepoint import resolve_as_of

Clock = Callable[[], datetime]
OPTIMIZATION_METHODS = ("EQUAL_WEIGHT", "INVERSE_VOLATILITY", "RISK_PARITY", "MIN_VARIANCE")


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    base_currency: str
    cash: float
    holdings: tuple[HoldingRecord, ...]
    as_of: datetime | None = None
    optimization: str | None = None
    max_weight: float | None = None


@dataclass(frozen=True, slots=True)
class SizingInput:
    symbol: str
    entry_price: float
    equity: float
    available_cash: float
    atr: float | None = None
    stop_pct: float | None = None
    asset_volatility: float | None = None
    adv_shares: float | None = None


def _risk(r: PortfolioReport) -> JSON:
    rr = r.risk
    return {
        "volatility": num(rr.portfolio_volatility.value),
        "max_drawdown": num(rr.portfolio_max_drawdown.value),
        "current_drawdown": num(rr.portfolio_current_drawdown.value),
        "average_correlation": num(rr.average_correlation.value),
        "hhi": num(rr.hhi.value),
        "effective_n": num(rr.effective_n.value),
        "max_days_to_liquidate": num(rr.max_days_to_liquidate.value),
        "level": level_name(r.portfolio_risk_level),
    }


def _limits(r: PortfolioReport) -> list[JSON]:
    return [
        {"name": c.name, "value": num(c.value), "limit": num(c.limit), "status": c.status}
        for c in r.limits.checks
    ]


def _shape(r: PortfolioReport) -> JSON:
    snap = r.risk.snapshot
    sym = {p.instrument_id: p.symbol for p in snap.positions}
    opt = None
    if r.target_weights is not None:
        tw = r.target_weights
        opt = {
            "method": tw.method,
            "weights": {sym.get(k, str(k)): num(v) for k, v in tw.weights.items()},
            "status": tw.status.value,
            "converged": tw.converged,
            "optimality_gap": num(tw.optimality_gap),
        }
    return {
        "positions": [
            {
                "symbol": p.symbol,
                "quantity": num(p.quantity),
                "price": num(p.price),
                "market_value": num(p.market_value),
                "weight": num(p.weight),
                "status": p.status.value,
                "flags": list(p.flags),
            }
            for p in snap.positions
        ],
        "total_value": num(snap.total_value),
        "cash_weight": num(snap.cash_weight),
        "risk": _risk(r),
        "correlation": [
            {"a": sym.get(a, str(a)), "b": sym.get(b, str(b)), "value": num(v)}
            for a, b, v in r.risk.correlations
        ],
        "limits": _limits(r),
        "optimization": opt,
    }


class PortfolioService:
    def __init__(self, data: MarketDataAccess, holdings: HoldingsRepository, clock: Clock) -> None:
        self._data, self._holdings, self._clock = data, holdings, clock

    def _input(
        self, as_of: datetime, base_currency: str, cash: float, holdings: tuple[HoldingRecord, ...]
    ) -> tuple[PortfolioInput, Trust, list[str]]:
        market: dict[int, InstrumentData] = {}
        trust = Trust.VERIFIED
        sources: list[str] = []
        for h in holdings:
            inst = self._data.instrument(h.instrument_id)
            raw = self._data.raw(h.instrument_id, Interval.D1)
            if inst is None or raw is None:
                continue  # Phase 8 reports NO_MARKET_DATA for it (never valued at 0)
            pts = to_price_points(
                raw, self._data.effective(as_of), get_calendar(inst.calendar_code)
            )
            t = map_trust("trust", raw.trust)
            trust = Trust.UNVERIFIED if t is Trust.UNVERIFIED else trust
            sources.append(raw.source)
            market[h.instrument_id] = InstrumentData(
                h.instrument_id,
                pts,
                raw.basis.value,
                raw.source,
                inst.currency,
                P8Trust.VERIFIED if t is Trust.VERIFIED else P8Trust.UNVERIFIED,
            )
        hold = tuple(
            Holding(h.instrument_id, h.symbol, h.quantity, h.cost_basis, h.sector) for h in holdings
        )
        return PortfolioInput(as_of, base_currency, cash, hold, market), trust, sources

    def _report(
        self,
        as_of: datetime,
        rec: HoldingsRecord,
        optimization: str | None,
        max_weight: float | None,
    ) -> tuple[PortfolioReport, Trust, list[str]]:
        inp, trust, sources = self._input(as_of, rec.base_currency, rec.cash, rec.holdings)
        report = build_portfolio_report(
            inp, optimization=optimization, max_weight=1.0 if max_weight is None else max_weight
        )
        return report, trust, [rec.source, *sources]

    def _result(
        self,
        report: PortfolioReport,
        value: JSON,
        trust: Trust,
        as_of: datetime,
        sources: list[str],
    ) -> ServiceResult[JSON]:
        status = worst_of(
            map_status("phase8.status", report.status),
            *(
                map_status("phase8.limit", c.status)
                for c in report.limits.checks
                if c.status == "UNKNOWN"
            ),
        )
        errors = report.risk.snapshot.errors
        return ServiceResult(
            status, value, trust, as_of, None, unique(sources), unique(report.flags), tuple(errors)
        )

    def analyse(self, req: AnalysisRequest) -> ServiceResult[JSON]:
        t = resolve_as_of(req.as_of, self._clock)
        if not self._data.is_configured():
            return not_configured(t)
        rec = HoldingsRecord(req.base_currency, req.cash, req.holdings)
        report, trust, sources = self._report(t, rec, req.optimization, req.max_weight)
        return self._result(report, _shape(report), trust, t, sources)

    def _stored(self, as_of: datetime) -> tuple[PortfolioReport, Trust, list[str]] | None:
        rec = self._holdings.get()
        return None if rec is None else self._report(as_of, rec, None, None)

    def stored(self, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = resolve_as_of(as_of, self._clock)
        if not self._holdings.is_configured() or not self._data.is_configured():
            return not_configured(t)
        got = self._stored(t)
        if got is None:
            return no_data(t, "NO_HOLDINGS_STORED")
        report, trust, sources = got
        return self._result(report, _shape(report), trust, t, sources)

    def risk(self, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = resolve_as_of(as_of, self._clock)
        if not self._holdings.is_configured() or not self._data.is_configured():
            return not_configured(t)
        got = self._stored(t)
        if got is None:
            return no_data(t, "NO_HOLDINGS_STORED")
        report, trust, sources = got
        return self._result(
            report, {"risk": _risk(report), "limits": _limits(report)}, trust, t, sources
        )

    def sizing(self, req: SizingInput) -> ServiceResult[JSON]:
        """Position-size and stop SUGGESTION (pure computation on the request's numbers)."""
        t = self._clock()
        optional = {
            "atr_value": req.atr,
            "stop_pct": req.stop_pct,
            "asset_volatility": req.asset_volatility,
            "adv_shares": req.adv_shares,
        }
        given = {k: v for k, v in optional.items() if v is not None}  # else engine defaults
        s = suggest(
            SizingRequest(req.symbol, req.entry_price, req.equity, req.available_cash, **given)
        )
        value: JSON = {
            "shares": s.shares,
            "stop": num(s.stop),
            "stop_method": s.stop_method,
            "binding": s.binding,
            "candidates": dict(s.candidates),
            "loss_at_stop": num(s.loss_at_stop),
            "flags": list(s.flags),
        }
        status = map_status("phase8.status", s.status)
        if status is ContractStatus.INVALID_INPUT:
            value = {**value, "shares": None}
        return ServiceResult(
            status, value, Trust.VERIFIED, t, None, ("REQUEST",), s.flags, s.errors
        )
