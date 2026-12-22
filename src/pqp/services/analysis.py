"""Composition of the Phase 5 intelligence engine and the P1 factor library for one market
view / one instrument at a decision time. Pure orchestration: every number comes from an
engine; this module only gathers inputs (PIT) and maps statuses through `status_map`."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pqp.core.enums import Interval
from pqp.factors import FactorInput, FactorInputError, evaluate
from pqp.factors.types import DualScore, PriceSeries
from pqp.intelligence.mtf import MTFReport
from pqp.intelligence.mtf import analyse as mtf_analyse
from pqp.intelligence.news import ClassifiedItem, EventBook, NewsItem, classify
from pqp.intelligence.opportunity import Opportunity, detect
from pqp.intelligence.regime import MarketInput, RegimeReport, analyse
from pqp.intelligence.risk import RiskAction, RiskScore, StockEvent, market_risk, stock_risk
from pqp.intelligence.types import DataContext
from pqp.services.bars import LastClose, MarketDataAccess
from pqp.services.repositories import InstrumentRecord, MarketSetup
from pqp.services.result import ContractStatus, Trust, unique, worst_of, worst_trust
from pqp.services.status_map import map_status, map_trust

NEWS_FEED_UNAVAILABLE = "NEWS_FEED_UNAVAILABLE"


@dataclass(frozen=True, slots=True)
class MarketContext:
    setup: MarketSetup
    regime: RegimeReport
    risk: RiskScore
    benchmark_daily: PriceSeries | None
    indices: dict[str, PriceSeries]
    sources: tuple[str, ...]
    trust: Trust
    status: ContractStatus = ContractStatus.OK  # market risk + observation coverage


def market_status(regime: RegimeReport, risk: RiskScore) -> ContractStatus:
    """Market risk status, worsened by missing (PARTIAL) or stale (STALE) observations."""
    obs = [map_status("phase5.observation", o.status) for o in regime.observations.values()]
    return worst_of(
        map_status("phase5.risk", risk.status),
        *(
            x if x is ContractStatus.STALE else ContractStatus.PARTIAL
            for x in obs
            if x is not ContractStatus.OK
        ),
    )


def market_context(setup: MarketSetup, data: MarketDataAccess, as_of: datetime) -> MarketContext:
    def daily(iid: int | None) -> PriceSeries | None:
        return None if iid is None else data.series(iid, Interval.D1, as_of)

    indices = {code: s for code, iid in setup.indices.items() if (s := daily(iid)) is not None}
    sectors = {sym: s for sym, iid in setup.sectors.items() if (s := daily(iid)) is not None}
    members = [s for iid in setup.members if (s := daily(iid)) is not None]
    leaders = [s for iid in setup.leaders if (s := daily(iid)) is not None]
    vix = daily(setup.vix)
    inp = MarketInput(
        as_of,
        indices,
        vix,
        dict(setup.rates),
        members,
        sectors,
        leaders,
        setup.benchmark,
        calendar_code=setup.calendar_code,
    )
    regime = analyse(inp)
    raws = [
        data.raw(i, Interval.D1)
        for i in (*setup.indices.values(), *setup.sectors.values(), *setup.members, *setup.leaders)
    ]
    if setup.vix is not None:
        raws.append(data.raw(setup.vix, Interval.D1))
    present = [r for r in raws if r is not None]
    sources = unique([*(r.source for r in present), *([setup.rates_source] if setup.rates else [])])
    trust = worst_trust(*(map_trust("trust", r.trust) for r in present))
    risk = market_risk(regime)
    return MarketContext(
        setup,
        regime,
        risk,
        indices.get(setup.benchmark),
        indices,
        sources,
        trust,
        market_status(regime, risk),
    )


@dataclass(frozen=True, slots=True)
class InstrumentAnalysis:
    instrument: InstrumentRecord
    as_of: datetime
    status: ContractStatus
    trust: Trust
    sources: tuple[str, ...]
    flags: tuple[str, ...]
    errors: tuple[str, ...]
    last: LastClose | None
    dual: DualScore | None
    mtf: MTFReport | None
    stock_risk: RiskScore | None = None
    stock_action: RiskAction | None = None
    opportunities: tuple[Opportunity, ...] = ()
    news: tuple[ClassifiedItem, ...] | None = None
    score_status: ContractStatus = ContractStatus.INSUFFICIENT_DATA
    risk_status: ContractStatus = ContractStatus.INSUFFICIENT_DATA
    thesis_reasons: tuple[str, ...] = field(default_factory=tuple)


def _known(item: NewsItem, as_of: datetime) -> bool:
    """PIT: an item counts only once this system had it (fetched_at) and it was published."""
    for ts in (item.fetched_at, item.published_at):
        if not isinstance(ts, datetime) or ts.utcoffset() is None or ts > as_of:
            return False
    return True


def _events(
    inst: InstrumentRecord, items: Sequence[NewsItem] | None, as_of: datetime
) -> tuple[tuple[ClassifiedItem, ...] | None, list[StockEvent] | None]:
    if items is None:
        return None, None  # feed not available: event risk unknown (never "no news")
    aliases = {inst.symbol: [inst.name] if inst.name else []}
    classified = tuple(classify(i, aliases) for i in items if _known(i, as_of))
    book = EventBook()
    book.add_all(classified)
    events = [
        StockEvent(c.direction, c.magnitude, c.evidence_type, c.key) for c in book.clusters.values()
    ]
    return classified, events


def analyse_instrument(
    inst: InstrumentRecord,
    data: MarketDataAccess,
    as_of: datetime,
    market: MarketContext | None,
    news: Sequence[NewsItem] | None,
    with_signals: bool = True,
    sector: PriceSeries | None = None,
) -> InstrumentAnalysis:
    """Scores, multi-period patterns, stock risk and opportunities for one instrument.
    `sector`: the daily series of the stock's sector ETF (sector-map-v1), when known."""
    series, raws = data.series_map(inst, as_of)
    sources = unique(r.source for r in raws)
    trust = worst_trust(*(map_trust("trust", r.trust) for r in raws))
    flags: list[str] = []
    last = data.last_close(inst, as_of)
    if Interval.D1 not in series:
        return InstrumentAnalysis(
            inst,
            as_of,
            ContractStatus.INSUFFICIENT_DATA,
            trust,
            sources,
            ("NO_DAILY_BARS",),
            (),
            last,
            None,
            None,
        )
    if trust is Trust.UNVERIFIED:
        flags.append("UNVERIFIED_MARKET_DATA")
    benchmark = market.benchmark_daily if market is not None else None
    # P1-3: the benchmark / market context feeds the scores - its trust and quality count too
    context_status = ContractStatus.OK
    if market is None or benchmark is None:
        flags.append("BENCHMARK_UNAVAILABLE")
        context_status = ContractStatus.PARTIAL
    else:
        if market.trust is Trust.UNVERIFIED:
            flags.append("UNVERIFIED_MARKET_CONTEXT")
            trust = Trust.UNVERIFIED
        if market.status is not ContractStatus.OK:
            flags.append(f"MARKET_CONTEXT_{market.status.value}")
            context_status = ContractStatus.PARTIAL
    try:
        dual = evaluate(
            FactorInput(
                as_of,
                series,
                {Interval.D1: benchmark} if benchmark else None,
                {Interval.D1: sector} if sector is not None else None,
                calendar_code=inst.calendar_code,
            )
        )
    except FactorInputError as exc:
        return InstrumentAnalysis(
            inst,
            as_of,
            ContractStatus.INVALID_INPUT,
            trust,
            sources,
            ("FACTOR_INPUT_INVALID",),
            (str(exc),),
            last,
            None,
            None,
        )
    mtf = mtf_analyse(series, as_of, cal_code=inst.calendar_code)
    score_status = worst_of(
        map_status("factors.safety_data", dual.entry_safety.data_status),
        ContractStatus.OK if dual.momentum.score is not None else ContractStatus.INSUFFICIENT_DATA,
        map_status("phase5.observation", mtf.periods[Interval.D1].status),
        context_status,
    )
    flags += [f"MOMENTUM:{f}" for f in dual.momentum.flags]
    flags += [f"ENTRY_SAFETY:{f}" for f in dual.entry_safety.flags]
    if not with_signals:
        return InstrumentAnalysis(
            inst,
            as_of,
            score_status,
            trust,
            sources,
            unique(flags),
            (),
            last,
            dual,
            mtf,
            score_status=score_status,
        )
    classified, events = _events(inst, news, as_of)
    if events is None:
        flags.append(NEWS_FEED_UNAVAILABLE)
    srisk, action, reasons = stock_risk(
        inst.symbol,
        as_of,
        mtf,
        series[Interval.D1],
        benchmark,
        dual,
        events,
        cal_code=inst.calendar_code,
    )
    ctx = DataContext(
        series[Interval.D1].source, last.known_at if last else None, "HISTORICAL", "BAR_START"
    )
    opps = detect(
        inst.symbol,
        as_of,
        dual,
        mtf,
        ctx,
        daily=series[Interval.D1],
        regime=market.regime if market else None,
        market=market.risk if market else None,
        stock=(srisk, action),
        valuation=None,  # Phase 6: DISABLED in decisions
        cal_code=inst.calendar_code,
    )
    if market is None:
        flags.append("MARKET_CONTEXT_UNAVAILABLE")
    risk_status = map_status("phase5.risk", srisk.status)
    statuses = [score_status, risk_status, *(map_status("phase5.signal", o.status) for o in opps)]
    trust = worst_trust(trust, *(map_trust("phase5.signal", o.status) for o in opps))
    return InstrumentAnalysis(
        inst,
        as_of,
        worst_of(*statuses),
        trust,
        sources,
        unique(flags),
        (),
        last,
        dual,
        mtf,
        srisk,
        action,
        tuple(opps),
        classified,
        score_status,
        risk_status,
        tuple(reasons),
    )
