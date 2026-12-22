"""Valuation service (Phase 6 `pqp.valuation`: point-in-time view, Bear / Base / Bull scenarios,
margin of safety, WACC x terminal-growth sensitivity). ALWAYS trust UNVERIFIED and DISABLED
downstream: the result is shown for research only and is never fed into a decision (signals,
assessments, portfolio). There is deliberately no parameter that changes this.

The standalone DCF engine (`pqp.valuation.dcf_engine`, BULL/BASE/BEAR/EXTREME_BEAR) is kept
isolated by its own architecture rule and is therefore not used here."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from pqp.services.bars import MarketDataAccess
from pqp.services.errors import NotFoundError
from pqp.services.live_valuation import LiveEntry, LiveValuations
from pqp.services.repositories import ValuationCase, ValuationInputRepository
from pqp.services.result import (
    ContractStatus,
    ServiceResult,
    no_data,
    not_configured,
    unique,
    worst_of,
)
from pqp.services.shapes import JSON, num
from pqp.services.status_map import VALUATION_IN_DECISIONS, VALUATION_TRUST, map_status
from pqp.services.timepoint import resolve_as_of
from pqp.valuation.contract import PitView, point_in_time
from pqp.valuation.dcf import sensitivity
from pqp.valuation.dcf_inputs import VERSION as DCF_INPUT_VERSION
from pqp.valuation.dcf_inputs import Quote
from pqp.valuation.fundamentals import build as build_fundamentals
from pqp.valuation.report import ValuationReport, build_report
from pqp.valuation.street import Street
from pqp.valuation.street import build as build_street

Clock = Callable[[], datetime]
UNVERIFIED_FLAGS = (
    "VALUATION_UNVERIFIED: Phase 6 pending independent review",
    f"VALUATION_IN_DECISIONS_{VALUATION_IN_DECISIONS}",
)


def _grid(case: ValuationCase, view: PitView) -> list[JSON]:
    a = case.base.dcf
    if a is None:
        return []
    waccs = [a.wacc + d for d in case.sensitivity_wacc_steps]
    growths = [a.terminal_growth + d for d in case.sensitivity_growth_steps]
    s = sensitivity(view, a, waccs, growths)
    return [
        {"wacc": num(w), "g": num(g), "value": num(v)}
        for w, row in zip(s.waccs, s.values, strict=True)
        for g, v in zip(s.terminal_growths, row, strict=True)
    ]


def _shape(case: ValuationCase, r: ValuationReport, view: PitView) -> JSON:
    sc = r.scenarios
    base = case.base.dcf
    return {
        "scenarios": [
            {"name": x.name, "fair_value": num(x.fair_value), "status": x.status.value}
            for x in (sc.bull, sc.base, sc.bear)
        ],
        "fair_value": num(r.margin.base_value),
        "margin_of_safety": num(r.margin.margin_of_safety),
        "valuation_status": r.valuation_status.value,
        "data_status": r.pit_status.value,
        "wacc": num(base.wacc) if base else None,
        "terminal_growth": num(base.terminal_growth) if base else None,
        "sensitivity": _grid(case, view),
        "disabled_downstream": True,
    }


def financial_table(entry: LiveEntry) -> list[JSON]:
    """The fiscal years the valuation used, as reported (SEC), newest first."""
    if entry.inputs is None:
        return []
    out: list[JSON] = []
    for p in entry.inputs.input.periods:
        row: JSON = {"period": p.label, "period_end": p.period_end.isoformat()}
        for name in TABLE_FIELDS:
            d = p.values.get(name)
            row[name] = num(d.value) if d is not None else None
        filed = [d.published_at for d in p.values.values() if d.published_at is not None]
        row["filed_at"] = max(filed).isoformat() if filed else None
        out.append(row)
    return out


TABLE_FIELDS = ("revenue", "operating_income", "net_income", "eps_diluted", "free_cash_flow",
                "operating_cash_flow", "capex", "cash", "total_debt", "book_equity",
                "diluted_shares", "tax_rate")  # fmt: skip


def live_details(entry: LiveEntry) -> JSON:
    b, d = entry.bundle, entry.inputs
    m = b.market

    def quote(q: Quote | None) -> JSON | None:
        return None if q is None else {"value": num(q.value), "date": q.on.isoformat(),
                                       "source": q.source}  # fmt: skip

    return {
        "rule_version": d.version if d else DCF_INPUT_VERSION,
        "calibration": "UNVALIDATED",
        "company": {
            "symbol": b.symbol,
            "name": b.name,
            "cik": b.cik,
            "sic": b.sic,
            "industry": b.sic_description,
        },
        "fetched_at": b.fetched_at.isoformat(),
        "sources": list(b.sources),
        "notes": list(b.notes),
        "applicable": d.applicable if d else False,
        "reasons": list(d.reasons) if d else [],
        "input_flags": list(d.flags) if d else [],
        "assumptions": [a.view() for a in d.assumptions] if d else [],
        "market": {
            "price": quote(m.price),
            "price_1y_ago": quote(m.price_1y_ago),
            "risk_free": quote(m.risk_free),
            "beta": quote(m.beta),
        },
        "financials": financial_table(entry),
        "fundamentals": fundamentals_view(entry),
        "crosscheck": entry.check.view() if entry.check else None,
    }


def street_of(entry: LiveEntry, report: ValuationReport, view: PitView) -> Street:
    b = entry.bundle
    return build_street(report.margin.current_price, b.consensus, b.sector_pe, b.market_pe,
                        entry.inputs, view, report.scenarios.base.fair_value)  # fmt: skip


def fundamentals_view(entry: LiveEntry) -> JSON | None:
    """fundamentals-v1 over the same SEC facts; WACC and tax rate from dcf-input-v1 (Base)."""
    b, d = entry.bundle, entry.inputs
    if not b.facts:
        return None
    base = {a.name: a.base for a in d.assumptions} if d else {}
    return build_fundamentals(b.facts, b.market, wacc=base.get("wacc"),
                              tax_rate=base.get("tax_rate")).view()  # fmt: skip


class ValuationService:
    def __init__(
        self,
        data: MarketDataAccess,
        inputs: ValuationInputRepository,
        clock: Clock,
        live: LiveValuations | None = None,
    ) -> None:
        self._data, self._inputs, self._clock = data, inputs, clock
        self._live = live

    @property
    def live(self) -> bool:
        return self._live is not None

    def _symbol(self, instrument_id: int) -> str | None:
        rec = (
            self._data.instrument(instrument_id) if self._data.instruments.is_configured() else None
        )
        return rec.symbol if rec is not None else None

    def _live_case(self, symbol: str | None) -> ValuationCase | None:
        """The cached live case; a miss starts the fetch in the background (when a loop runs)."""
        if self._live is None or symbol is None:
            return None
        entry = self._live.cached(symbol)
        if entry is None:
            self._live.start(symbol)
            return None
        return entry.case

    def sic(self, symbol: str) -> str | None:
        """The SEC SIC code of `symbol` from the cached filings (None if not fetched / none)."""
        entry = self._live.cached(symbol) if self._live is not None else None
        return entry.bundle.sic if entry is not None else None

    def collecting(self, symbol: str) -> bool:
        return self._live is not None and self._live.collecting(symbol)

    async def prepare(self, symbol: str, wait: float = 8.0) -> None:
        """Fetch live inputs for `symbol` (waits at most `wait` s; the fetch goes on after)."""
        if self._live is not None:
            await self._live.ensure(symbol, wait)

    def street_for_symbol(self, symbol: str, as_of: datetime) -> Street | None:
        """street-v1 over the cached live inputs (None: not fetched, no statements, or a
        crosscheck-v1 disagreement). Used by the research hint's V."""
        case = self._live_case(symbol)
        entry = self._live.cached(symbol) if self._live is not None else None
        if case is None or entry is None:
            return None
        view = point_in_time(case.input, as_of)
        report = build_report(view, case.bear, case.base, case.bull, case.peers)
        return street_of(entry, report, view)

    def report_for_symbol(self, symbol: str, as_of: datetime) -> ValuationReport | None:
        case = self._live_case(symbol)
        if case is None:
            return None
        return build_report(point_in_time(case.input, as_of), case.bear, case.base, case.bull,
                            case.peers)  # fmt: skip

    async def symbol_valuation(self, symbol: str) -> ServiceResult[JSON]:
        """Valuation of any US stock from its SEC filings (dcf-input-v1 + Phase 6 engine)."""
        t = resolve_as_of(None, self._clock)
        if self._live is None:
            return not_configured(t, *UNVERIFIED_FLAGS, "FINANCIALS_NOT_CONFIGURED",
                                  trust=VALUATION_TRUST)  # fmt: skip
        sym = symbol.upper()
        entry = await self._live.ensure(sym)
        if entry is None:
            return no_data(t, "VALUATION_COLLECTING", *UNVERIFIED_FLAGS, trust=VALUATION_TRUST)
        # "now" is read after the fetch: inputs received during this request are known by now
        # (read before, the point-in-time view would drop every just-fetched fact)
        t = resolve_as_of(None, self._clock)
        details = live_details(entry)
        sources = tuple(entry.bundle.sources) or ("UNKNOWN",)
        cc = entry.check
        if entry.case is None:
            blocked = cc is not None and cc.blocking
            flag = "CROSSCHECK_DISAGREE" if blocked else "NO_FINANCIAL_STATEMENTS"
            errors = (*(cc.reasons if blocked and cc else ()), *entry.bundle.notes)
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA,
                                 {"report": None, "inputs": details, "street": None},
                                 VALUATION_TRUST, t, None, sources,
                                 unique([*UNVERIFIED_FLAGS, flag, *(cc.flags if cc else ())]),
                                 tuple(errors))  # fmt: skip
        case = entry.case
        view = point_in_time(case.input, t)
        report = build_report(view, case.bear, case.base, case.bull, case.peers)
        status = worst_of(
            map_status("phase6.status", report.status),
            map_status("phase6.pit", report.pit_status),
            map_status("phase6.valuation_status", report.valuation_status),
        )
        flags = unique([*UNVERIFIED_FLAGS, *(entry.inputs.flags if entry.inputs else ()),
                        *report.flags, *(cc.flags if cc else ())])  # fmt: skip
        street = street_of(entry, report, view)
        errors = (*(f"missing input: {m}" for m in report.missing_inputs),
                  *(entry.inputs.reasons if entry.inputs else ()))  # fmt: skip
        value = {"report": _shape(case, report, view) | {
                     "valuation_score": num(report.valuation_score),
                     "confidence": num(report.valuation_confidence),
                     "scenario_reasons": {s.name: list(s.reasons) for s in
                                          (report.scenarios.bear, report.scenarios.base,
                                           report.scenarios.bull)},
                     "current_price": num(report.margin.current_price),
                 }, "inputs": details, "street": street.view()}  # fmt: skip
        return ServiceResult(status, value, VALUATION_TRUST, t, None, sources, flags, errors)

    def report(self, instrument_id: int, as_of: datetime) -> ValuationReport | None:
        """The Phase 6 report on the same point-in-time view as `valuation`, or None when no
        input is configured. Read-only; used by the research hint ONLY when the server opts in
        with PQP_HINT_USE_VALUATION=1 (CLAUDE.md: UNVERIFIED, default DISABLED). It changes
        nothing in `valuation` and VALUATION_IN_DECISIONS stays DISABLED everywhere else."""
        if self._live is not None:
            return self.report_for_symbol(self._symbol(instrument_id) or "", as_of)
        if not self._inputs.is_configured():
            return None
        case = self._inputs.get(instrument_id)
        if case is None:
            return None
        return build_report(point_in_time(case.input, as_of), case.bear, case.base, case.bull,
                            case.peers)  # fmt: skip

    def valuation(self, instrument_id: int, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = resolve_as_of(as_of, self._clock)
        if not self._inputs.is_configured() and self._live is None:
            return not_configured(t, *UNVERIFIED_FLAGS, trust=VALUATION_TRUST)
        if self._data.instruments.is_configured() and self._data.instrument(instrument_id) is None:
            raise NotFoundError("instrument", instrument_id)
        if self._live is not None:
            symbol = self._symbol(instrument_id)
            case = self._live_case(symbol)
            if case is None:
                entry = self._live.cached(symbol or "")
                flag = "NO_FINANCIAL_STATEMENTS" if entry is not None else "VALUATION_COLLECTING"
                return no_data(t, flag, *UNVERIFIED_FLAGS, trust=VALUATION_TRUST)
        else:
            case = self._inputs.get(instrument_id)
        if case is None:
            return no_data(t, "NO_VALUATION_INPUT", *UNVERIFIED_FLAGS, trust=VALUATION_TRUST)
        view = point_in_time(case.input, t)  # only data known by as_of (PIT)
        report = build_report(view, case.bear, case.base, case.bull, case.peers)
        status = worst_of(
            map_status("phase6.status", report.status),
            map_status("phase6.pit", report.pit_status),
            map_status("phase6.valuation_status", report.valuation_status),
        )
        flags = unique([*UNVERIFIED_FLAGS, *report.flags])
        sources = unique(d.source for d in view.market.values()) or ("UNKNOWN",)
        errors = tuple(f"missing input: {m}" for m in report.missing_inputs)
        return ServiceResult(
            status, _shape(case, report, view), VALUATION_TRUST, t, None, sources, flags, errors
        )
