"""Research read services: market overview, watchlists, instruments, intelligence feed."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.intelligence.risk import ACTION_SEVERITY, RiskAction
from pqp.services.analysis import (
    InstrumentAnalysis,
    MarketContext,
    analyse_instrument,
    market_context,
)
from pqp.services.bars import MarketDataAccess, visible_bars
from pqp.services.errors import NotFoundError
from pqp.services.paging import PageRequest, paginate
from pqp.services.repositories import (
    InstrumentRecord,
    MarketSetupRepository,
    NewsRepository,
    WatchlistRepository,
)
from pqp.services.result import (
    ContractStatus,
    ServiceResult,
    Trust,
    not_configured,
    unique,
    worst_of,
    worst_trust,
)
from pqp.services.shapes import (
    JSON,
    iso,
    level_name,
    momentum,
    news,
    num,
    opportunity,
    risk_summary,
    safety,
)
from pqp.services.technical import technical_view
from pqp.services.timepoint import resolve_as_of

Clock = Callable[[], datetime]
ALERT_MIN_LEVEL = 2  # R2+ or a review / exit action is listed as an alert (display rule)


def _as_of(as_of: datetime | None, clock: Clock) -> datetime:
    return resolve_as_of(as_of, clock)


# R10-3: user-facing market states <- Phase 5 regime labels (display mapping, no new rule)
STATE_LABELS = {"TRENDING_UP": "Bullish", "TRENDING_DOWN": "Bearish", "RANGE_BOUND": "Sideways",
                "HIGH_VOLATILITY": "High Volatility", "RISK_ON": "Risk On",
                "RISK_OFF": "Risk Off", "TRANSITION": "Transition"}  # fmt: skip


def regime_states(reg: Any) -> list[JSON]:
    """Every rule with its state (ACTIVE / INACTIVE / UNKNOWN when inputs are missing), the rule
    text as its basis, the inputs used and the newest observation date of those inputs."""
    out: list[JSON] = []
    for inf in reg.inferences:
        obs = [reg.observations[n] for n in inf.evidence if n in reg.observations]
        missing = [o.name for o in obs if o.status != "OK"]
        dates = [o.as_of for o in obs if o.as_of is not None and o.status == "OK"]
        newest = max((d.date() if isinstance(d, datetime) else d for d in dates), default=None)
        out.append({"state": STATE_LABELS.get(inf.label, inf.label), "label": inf.label,
                    "status": "UNKNOWN" if missing else ("ACTIVE" if inf.active else "INACTIVE"),
                    "basis": inf.rule, "inputs": list(inf.evidence), "missing_inputs": missing,
                    "confidence": num(inf.confidence),
                    "newest_input": newest.isoformat() if newest else None})  # fmt: skip
    return out


class MarketOverviewService:
    def __init__(self, data: MarketDataAccess, market: MarketSetupRepository, clock: Clock) -> None:
        self._data, self._market, self._clock = data, market, clock

    def benchmark_ids(self) -> list[int]:
        """Primary benchmark index first, then the configured sector ETFs (RS references)."""
        setup = self._market.get()
        if setup is None:
            return []
        primary = setup.indices.get(setup.benchmark)
        return [*([primary] if primary is not None else []), *setup.sectors.values()]

    def context(self, as_of: datetime) -> MarketContext | None:
        setup = self._market.get()
        if setup is None or not self._data.is_configured():
            return None
        return market_context(setup, self._data, as_of)

    def overview(self, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = _as_of(as_of, self._clock)
        ctx = self.context(t)
        if ctx is None:
            return not_configured(t)
        indices: list[JSON] = []
        known: list[datetime] = []
        for code in ctx.setup.indices:
            iid = ctx.setup.indices[code]
            inst = self._data.instrument(iid)
            last = self._data.last_close(inst, t) if inst is not None else None
            if last is not None:
                known.append(last.known_at)
            indices.append(
                {
                    "symbol": code,
                    "close": num(last.close) if last else None,
                    "change_pct": num(last.change_pct) if last else None,
                    "as_of": iso(last.known_at) if last else None,
                }
            )
        reg = ctx.regime
        active = [i for i in reg.inferences if i.active]
        primary = next((i for i in active if i.label == reg.primary), None)
        quality = [
            {"source": o.source, "status": o.status, "detail": o.detail or o.name}
            for o in reg.observations.values()
            if o.status != "OK"
        ]
        status = ctx.status
        value: JSON = {
            "indices": indices,
            "regime": {
                "primary": reg.primary,
                "secondary": [i.label for i in active if i.label != reg.primary],
                "confidence": num(primary.confidence) if primary else None,
            },
            "market_risk": risk_summary(ctx.risk),
            "data_quality": quality,
            "states": regime_states(reg),
        }
        return ServiceResult(
            status,
            value,
            ctx.trust,
            t,
            max(known) if known else None,
            ctx.sources,
            unique(reg.flags),
            (),
        )


class InstrumentService:
    def __init__(
        self,
        data: MarketDataAccess,
        market: MarketOverviewService,
        news_repo: NewsRepository,
        clock: Clock,
    ) -> None:
        self._data, self._market, self._news, self._clock = data, market, news_repo, clock

    def _instrument(self, instrument_id: int) -> InstrumentRecord:
        inst = self._data.instrument(instrument_id)
        if inst is None:
            raise NotFoundError("instrument", instrument_id)
        return inst

    def analysis(
        self,
        inst: InstrumentRecord,
        as_of: datetime,
        market: MarketContext | None,
        with_signals: bool = True,
    ) -> InstrumentAnalysis:
        return analyse_instrument(
            inst, self._data, as_of, market, self._news.get(inst.instrument_id), with_signals
        )

    def detail(self, instrument_id: int, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = _as_of(as_of, self._clock)
        if not self._data.is_configured():
            return not_configured(t)
        inst = self._instrument(instrument_id)
        a = self.analysis(inst, t, self._market.context(t), with_signals=False)
        periods = (
            []
            if a.mtf is None
            else [
                {
                    "interval": p.interval.value,
                    "trend": p.trend.value,
                    "status": p.status,
                    "flags": list(p.flags),
                }
                for p in a.mtf.periods.values()
            ]
        )
        value: JSON = {
            "instrument_id": inst.instrument_id,
            "symbol": inst.symbol,
            "name": inst.name,
            "asset_type": inst.asset_type.value,
            "last": num(a.last.close) if a.last else None,
            "as_of": iso(a.last.known_at) if a.last else None,
            "momentum": momentum(a.dual.momentum if a.dual else None),
            "entry_safety": safety(a.dual.entry_safety if a.dual else None),
            "periods": periods,
        }
        return ServiceResult(
            a.score_status if a.dual else a.status,
            value,
            a.trust,
            t,
            a.last.known_at if a.last else None,
            a.sources,
            a.flags,
            a.errors,
        )

    def bars(
        self,
        instrument_id: int,
        interval: Interval,
        page: PageRequest,
        as_of: datetime | None = None,
    ) -> ServiceResult[list[JSON]]:
        t = _as_of(as_of, self._clock)
        if not self._data.is_configured():
            return not_configured(t)
        inst = self._instrument(instrument_id)
        raw = self._data.raw(instrument_id, interval)
        if raw is None:
            return ServiceResult(
                ContractStatus.INSUFFICIENT_DATA,
                None,
                Trust.VERIFIED,
                t,
                flags=(f"NO_BARS:{Interval(interval).value}",),
            )
        pit = visible_bars(raw, t, get_calendar(inst.calendar_code))
        rows, info = paginate(pit, page)
        value = [
            {
                "ts": iso(p.bar.ts),
                "open": num(p.bar.open),
                "high": num(p.bar.high),
                "low": num(p.bar.low),
                "close": num(p.bar.close),
                "volume": num(p.bar.volume),
                "is_final": p.is_final,
            }
            for p in rows
        ]
        final = [p for p in pit if p.is_final]
        status = ContractStatus.OK if final else ContractStatus.INSUFFICIENT_DATA
        trust = Trust.VERIFIED if raw.trust == "VERIFIED" else Trust.UNVERIFIED
        return ServiceResult(
            status, value, trust, t, final[-1].known_at if final else None, (raw.source,), page=info
        )

    def technical(
        self, instrument_id: int, timeframe: str, as_of: datetime | None = None, limit: int = 200
    ) -> ServiceResult[JSON]:
        """R9-5: indicators on one timeframe (15m / 1h / 4h / 1d / 1w)."""
        t = _as_of(as_of, self._clock)
        if not self._data.is_configured():
            return not_configured(t)
        inst = self._instrument(instrument_id)
        benches = [b for i in self._market.benchmark_ids()
                   if (b := self._data.instrument(i)) is not None]  # fmt: skip
        return technical_view(self._data, inst, timeframe, t, benches, limit)

    def intelligence(
        self, instrument_id: int, as_of: datetime | None = None
    ) -> ServiceResult[JSON]:
        t = _as_of(as_of, self._clock)
        if not self._data.is_configured():
            return not_configured(t)
        inst = self._instrument(instrument_id)
        a = self.analysis(inst, t, self._market.context(t))
        if a.dual is None:
            return ServiceResult(a.status, None, a.trust, t, None, a.sources, a.flags, a.errors)
        value: JSON = {
            "opportunities": [opportunity(o) for o in a.opportunities],
            "stock_risk": risk_summary(a.stock_risk),
            "news": news(a.news),
        }
        return ServiceResult(
            a.status,
            value,
            a.trust,
            t,
            a.last.known_at if a.last else None,
            a.sources,
            a.flags,
            a.errors,
        )


class WatchlistService:
    def __init__(
        self,
        repo: WatchlistRepository,
        data: MarketDataAccess,
        instruments: InstrumentService,
        market: MarketOverviewService,
        clock: Clock,
    ) -> None:
        self._repo, self._data, self._instruments = repo, data, instruments
        self._market, self._clock = market, clock

    def list(self, page: PageRequest) -> ServiceResult[list[JSON]]:
        t = self._clock()
        if not self._repo.is_configured():
            return not_configured(t)
        rows, info = paginate(list(self._repo.list()), page)
        value = [{"id": w.id, "name": w.name, "size": len(w.instrument_ids)} for w in rows]
        return ServiceResult(ContractStatus.OK, value, as_of=t, page=info)

    def detail(
        self, watchlist_id: str, page: PageRequest, as_of: datetime | None = None
    ) -> ServiceResult[JSON]:
        t = _as_of(as_of, self._clock)
        if not self._repo.is_configured():
            return not_configured(t)
        wl = self._repo.get(watchlist_id)
        if wl is None:
            raise NotFoundError("watchlist", watchlist_id)
        ids, info = paginate(list(wl.instrument_ids), page)
        if not self._data.is_configured():
            rows: list[JSON] = [
                {
                    "instrument_id": i,
                    "symbol": None,
                    "last": None,
                    "change_pct": None,
                    "momentum": None,
                    "entry_safety": None,
                    "risk_level": None,
                    "status": "INSUFFICIENT_DATA",
                }
                for i in ids
            ]
            res: ServiceResult[JSON] = not_configured(t)
            return ServiceResult(
                res.status,
                {"id": wl.id, "name": wl.name, "rows": rows},
                as_of=t,
                flags=res.flags,
                page=info,
            )
        market = self._market.context(t)
        rows = []
        statuses: list[ContractStatus] = []
        trusts: list[Trust] = []
        sources: list[str] = []
        flags: list[str] = []
        known: list[datetime] = []
        for iid in ids:
            inst = self._data.instrument(iid)
            if inst is None:
                rows.append(
                    {
                        "instrument_id": iid,
                        "symbol": None,
                        "last": None,
                        "change_pct": None,
                        "momentum": None,
                        "entry_safety": None,
                        "risk_level": None,
                        "status": "INSUFFICIENT_DATA",
                    }
                )
                statuses.append(ContractStatus.INSUFFICIENT_DATA)
                flags.append(f"UNKNOWN_INSTRUMENT:{iid}")
                continue
            a = self._instruments.analysis(inst, t, market)
            statuses.append(a.status)
            trusts.append(a.trust)
            sources += a.sources
            if a.last is not None:
                known.append(a.last.known_at)
            rows.append(
                {
                    "instrument_id": iid,
                    "symbol": inst.symbol,
                    "last": num(a.last.close) if a.last else None,
                    "change_pct": num(a.last.change_pct) if a.last else None,
                    "momentum": num(a.dual.momentum.score) if a.dual else None,
                    "entry_safety": num(a.dual.entry_safety.score) if a.dual else None,
                    "risk_level": level_name(a.stock_risk.level) if a.stock_risk else None,
                    "status": a.status.value,
                }
            )
        status = worst_of(*statuses) if statuses else ContractStatus.INSUFFICIENT_DATA
        return ServiceResult(
            status,
            {"id": wl.id, "name": wl.name, "rows": rows},
            worst_trust(*trusts),
            t,
            max(known) if known else None,
            unique(sources),
            unique(flags),
            page=info,
        )


class IntelligenceFeedService:
    """Alerts and opportunities across every instrument of every watchlist."""

    def __init__(
        self,
        watchlists: WatchlistRepository,
        data: MarketDataAccess,
        instruments: InstrumentService,
        market: MarketOverviewService,
        clock: Clock,
    ) -> None:
        self._watchlists, self._data, self._instruments = watchlists, data, instruments
        self._market, self._clock = market, clock

    def feed(self, page: PageRequest, as_of: datetime | None = None) -> ServiceResult[JSON]:
        t = _as_of(as_of, self._clock)
        if not self._watchlists.is_configured() or not self._data.is_configured():
            return not_configured(t)
        ids = list(dict.fromkeys(i for w in self._watchlists.list() for i in w.instrument_ids))
        chunk, info = paginate(ids, page)
        market = self._market.context(t)
        alerts: list[dict[str, Any]] = []
        opps: list[dict[str, Any]] = []
        statuses: list[ContractStatus] = []
        trusts: list[Trust] = []
        sources: list[str] = []
        if (
            market is not None
            and market.risk.level is not None
            and (market.risk.level >= ALERT_MIN_LEVEL)
            and page.cursor is None
        ):
            alerts.append(
                {
                    "scope": "MARKET",
                    "instrument_id": None,
                    "symbol": None,
                    "level": level_name(market.risk.level),
                    "action": None,
                    "evidence": list(market.risk.risk_evidence),
                    "as_of": iso(market.risk.as_of),
                }
            )
        for iid in chunk:
            inst = self._data.instrument(iid)
            if inst is None:
                statuses.append(ContractStatus.INSUFFICIENT_DATA)
                continue
            a = self._instruments.analysis(inst, t, market)
            statuses.append(a.status)
            trusts.append(a.trust)
            sources += a.sources
            r = a.stock_risk
            severe = (
                a.stock_action is not None
                and ACTION_SEVERITY[a.stock_action]
                >= (ACTION_SEVERITY[RiskAction.REDUCE_RISK_REVIEW])
            )
            if r is not None and ((r.level is not None and r.level >= ALERT_MIN_LEVEL) or severe):
                alerts.append(
                    {
                        "scope": "STOCK",
                        "instrument_id": iid,
                        "symbol": inst.symbol,
                        "level": level_name(r.level),
                        "action": a.stock_action.value if a.stock_action else None,
                        "evidence": list(r.risk_evidence),
                        "as_of": iso(r.as_of),
                    }
                )
            opps += [
                {"instrument_id": iid, "symbol": inst.symbol, **opportunity(o)}
                for o in a.opportunities
            ]
        status = worst_of(*statuses) if statuses else ContractStatus.INSUFFICIENT_DATA
        return ServiceResult(
            status,
            {"alerts": alerts, "opportunities": opps},
            worst_trust(*trusts),
            t,
            None,
            unique(sources),
            page=info,
        )
