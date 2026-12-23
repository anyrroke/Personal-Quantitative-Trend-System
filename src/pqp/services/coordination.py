"""Phase 11 section 11 strategy coordination service (`coordination-v1`).

Reads the outputs of the existing strategy services (CTA rows incl. multi-timeframe, options
sentiment or the options edge page, the SEC/DCF valuation) and the independent portfolio risk
service, then runs pqp.coordination. Research output and simulated allocations only.

Request budget: all sources are requested together and awaited for at most WAIT_SECONDS; what
has not arrived is reported as collecting / UNKNOWN (the slower fetches keep running and fill
their own caches, so the page's next poll sees them). Options and valuation are fetched only for
the held symbols and those asked for (`detail`), at most DETAIL_MAX - for the others they are
UNKNOWN with reason NOT_REQUESTED, never filled in."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from pqp.coordination import coordinate, signals, simulate
from pqp.coordination.config import CoordinationConfig
from pqp.portfolio_risk import book, engine
from pqp.portfolio_risk.common import RiskError, jsonable
from pqp.portfolio_risk.data import last_prices
from pqp.services.errors import InvalidRequestError
from pqp.services.portfolio_risk import SYMBOL_RE, PortfolioRiskService, compute, deadline
from pqp.services.result import ContractStatus, ServiceResult, Trust

log = logging.getLogger(__name__)
WAIT_SECONDS = 4.0  # signals; the whole request is bounded by DEADLINE_SECONDS
DETAIL_MAX = 8
MAX_SYMBOLS = 30
BASE_FLAGS = ("UNVERIFIED_SIGNAL", "NO_ADVICE", "SIMULATION_ONLY", "NO_EXECUTION",
              "UNCALIBRATED_RULES")  # fmt: skip


def _syms(text: str | None) -> list[str]:
    out = []
    for s in (text or "").split(","):
        s = s.strip().upper()
        if not s:
            continue
        if not SYMBOL_RE.match(s):
            raise InvalidRequestError(f"invalid symbol {s!r}")
        out.append(s)
    return list(dict.fromkeys(out))


class CoordinationService:
    def __init__(self, clock: Callable[[], datetime], risk: PortfolioRiskService, cta: Any,
                 edge: Any = None, valuation: Any = None, live: Any = None,
                 wait_seconds: float = WAIT_SECONDS) -> None:  # fmt: skip
        self._clock = clock
        self.risk = risk
        self.cta = cta
        self.edge = edge
        self.valuation = valuation
        self.live = live
        self._wait = wait_seconds
        self.cfg = CoordinationConfig.from_mapping(risk.settings.coordination)

    async def _options(self, sym: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        sent = None
        if self.live is not None:
            try:
                # synchronous (may hit the network): run it off the event loop so the
                # gather() timeout still holds and other requests are not blocked
                r = await asyncio.to_thread(self.live.options_underlying, sym)
                v = r.value if r is not None else None
                if isinstance(v, dict) and v.get("status") not in (None, "NOT_AVAILABLE"):
                    sent = v
            except Exception as exc:  # reported as UNKNOWN, never assumed
                log.info("coordination: options sentiment %s: %s", sym, exc)
        if sent is not None or self.edge is None:
            return sent, None
        r = await self.edge.page(sym)
        return None, r.value if isinstance(r.value, dict) else None

    async def _valuation(self, sym: str) -> tuple[dict[str, Any] | None, datetime | None, str]:
        if self.valuation is None:
            return None, None, "VALUATION_NOT_CONFIGURED"
        r = await self.valuation.symbol_valuation(sym)
        return (r.value if isinstance(r.value, dict) else None), r.as_of, str(r.status)

    async def gather(self, symbols: Sequence[str], detail: Sequence[str], equity: float,
                     refresh: bool = False) -> dict[str, Any]:  # fmt: skip
        """All signals for `symbols` (CTA for all, options / valuation for `detail`)."""
        bench = self.cfg.regime_benchmark
        now = self._clock()
        cta_task = asyncio.ensure_future(self.cta.rows([*symbols, bench], equity, refresh))
        opt_tasks = {s: asyncio.ensure_future(self._options(s)) for s in detail}
        val_tasks = {s: asyncio.ensure_future(self._valuation(s)) for s in detail}
        everything: set[asyncio.Future[Any]] = {cta_task, *opt_tasks.values(),
                                                 *val_tasks.values()}  # fmt: skip
        await asyncio.wait(everything, timeout=self._wait)
        rows: dict[str, dict[str, Any]] = {}
        errors: dict[str, str] = {}
        pending: list[str] = []
        if cta_task.done() and not cta_task.exception():
            rows, errors, pending = cta_task.result()
        else:
            pending = list(symbols)
        out: list[signals.Signal] = []
        collecting: dict[str, list[str]] = {"cta": list(pending), "options": [],
                                            "valuation": []}  # fmt: skip
        for s in symbols:
            if s in rows or s in errors:
                out += signals.from_cta(rows.get(s), s, now, self.cfg, errors.get(s))
            else:
                out += signals.from_cta(None, s, now, self.cfg)
            t = opt_tasks.get(s)
            if t is not None and t.done() and not t.exception():
                sent, edge = t.result()
                out.append(signals.from_options(s, now, self.cfg, sent, edge))
            else:
                if t is not None:
                    collecting["options"].append(s)
                sig = signals.from_options(s, now, self.cfg)
                if t is None:
                    sig = sig.__class__(**{**sig.__dict__, "explanation":
                                           "options not requested for this symbol (NOT_REQUESTED)",
                                           "flags": ("NOT_REQUESTED",)})  # fmt: skip
                out.append(sig)
            v = val_tasks.get(s)
            if v is not None and v.done() and not v.exception():
                val, as_of, st = v.result()
                out.append(signals.from_valuation(s, val, as_of, now, self.cfg, st))
            else:
                if v is not None:
                    collecting["valuation"].append(s)
                out.append(signals.from_valuation(
                    s, None, None, now, self.cfg,
                    "collecting" if v is not None else "NOT_REQUESTED"))  # fmt: skip
        prices = {s: {"cta_close": rows[s].get("close")} for s in rows}
        return {"signals": out, "benchmark_row": rows.get(bench), "collecting": collecting,
                "errors": errors, "prices": prices}  # fmt: skip

    @deadline("COORDINATION_COLLECTING")
    async def overview(self, pid: str, symbols: str | None = None, detail: str | None = None,
                       regime: str | None = None, refresh: bool = False
                       ) -> ServiceResult[Any]:  # fmt: skip
        held = self.risk.symbols_of(pid)
        extra = _syms(symbols)
        pool = list(getattr(self.cta.cfg, "universe", ()) or ()) if not extra else []
        syms = list(dict.fromkeys([*held, *extra, *pool]))[:MAX_SYMBOLS]
        det = list(dict.fromkeys([*held, *_syms(detail)]))[:DETAIL_MAX]
        if regime and self.risk.settings.regime_map.rule(regime) is None:
            raise InvalidRequestError(f"unknown regime {regime}")
        sig_task = asyncio.ensure_future(self.gather(syms, det, 1_000_000.0, refresh))
        mkt_task = asyncio.ensure_future(self.risk.market(pid, syms, refresh))
        got, mkt = await asyncio.gather(sig_task, mkt_task)
        pf, md, pending, failed = mkt
        now = self._clock()
        if pf is None or md is None:
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA,
                                 jsonable({"id": pid, "collecting_prices": pending,
                                           "collecting": got["collecting"],
                                           "failed": failed}),
                                 Trust.UNVERIFIED, now, None, (),
                                 ("COORDINATION_COLLECTING", *BASE_FLAGS))  # fmt: skip
        out = await compute(self._run, pf, md, got, regime, now)
        out["collecting"] = got["collecting"]
        out["fetch_errors"] = got["errors"]
        out["universe"] = syms
        out["detail_symbols"] = det
        flags = ["COORDINATION_COLLECTING"] if any(got["collecting"].values()) else []
        st = ContractStatus.PARTIAL if out.get("status") != "INSUFFICIENT_DATA" else \
            ContractStatus.INSUFFICIENT_DATA  # fmt: skip
        return ServiceResult(st, jsonable(out), Trust.UNVERIFIED, now, now,
                             ("cta-v1 (yahoo, delayed)", "options (delayed)",
                              "valuation (SEC filings)", "portfolio-risk-v1"),
                             tuple(dict.fromkeys([*flags, *BASE_FLAGS])))  # fmt: skip

    def _run(self, pf: book.Portfolio, md: engine.MarketData, got: Mapping[str, Any],
             regime: str | None, now: datetime) -> dict[str, Any]:  # fmt: skip
        s = self.risk.settings
        prices, _ = engine.prices_for(pf, md)
        val = book.value(pf, prices, md.fx)
        if val.nav is None:
            return {"status": "INSUFFICIENT_DATA", "reason": "portfolio cannot be valued",
                    "unvalued": list(val.unvalued)}  # fmt: skip
        _, expo, _, _, _ = engine.exposures_of(pf, val, md)
        last = {k: v[1] for k, v in last_prices(md.closes, md.as_of).items()}
        src = {k: {**v, "risk_close": last.get(k)} for k, v in got["prices"].items()}
        inp = coordinate.Inputs(
            expo, val.cash_weight or 0.0, md.closes, md.as_of, got["signals"], s.taxonomy,
            s.budget, s.risk, s.regime_map, self.cfg, got["benchmark_row"], src,
            regime_override=regime, allow_short=pf.allow_short)  # fmt: skip
        out = coordinate.run(inp, now)
        out["portfolio"] = {"id": pf.id, "name": pf.name, "kind": pf.kind.value,
                            "nav": val.nav, "cash_weight": val.cash_weight}  # fmt: skip
        return out

    @deadline("COORDINATION_COLLECTING")
    async def whatif(self, pid: str, edits: Sequence[Mapping[str, Any]]) -> ServiceResult[Any]:
        if not edits or len(edits) > 30:
            raise InvalidRequestError("1 to 30 edits")
        held = self.risk.symbols_of(pid)
        named = [str(e.get(k)).upper() for e in edits for k in ("symbol", "sell", "buy")
                 if e.get(k)]  # fmt: skip
        for x in named:
            if not SYMBOL_RE.match(x):
                raise InvalidRequestError(f"invalid symbol {x!r}")
        syms = list(dict.fromkeys([*held, *named]))[:MAX_SYMBOLS]
        got, mkt = await asyncio.gather(self.gather(syms, [], 1_000_000.0),
                                        self.risk.market(pid, named))  # fmt: skip
        pf, md, pending, failed = mkt
        now = self._clock()
        if pf is None or md is None:
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA,
                                 jsonable({"id": pid, "collecting_prices": pending,
                                           "failed": failed}),
                                 Trust.UNVERIFIED, now, None, (),
                                 ("COORDINATION_COLLECTING", *BASE_FLAGS))  # fmt: skip
        try:
            out = await compute(simulate.run, pf, edits, md, self.risk.context(),
                                          got["signals"], now)  # fmt: skip
        except (RiskError, KeyError, ValueError, TypeError) as exc:
            raise InvalidRequestError(f"invalid edit: {exc}") from exc
        return ServiceResult(ContractStatus.PARTIAL, jsonable(out), Trust.UNVERIFIED, now, now,
                             ("portfolio-risk-v1", "cta-v1"),
                             ("WHAT_IF_COPY", *BASE_FLAGS))  # fmt: skip


__all__ = ["CoordinationService"]
