"""Back-test service (Phase 7). Historical simulation on an authorised dataset only; with no
dataset configured nothing is run (INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED). Phase 6
valuation signals stay DISABLED: `allow_unverified` is always False here."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime

from pqp.backtest.costs import CostModel
from pqp.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from pqp.backtest.record import build_record
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.services.errors import NotFoundError
from pqp.services.repositories import (
    BacktestDatasetRepository,
    BacktestRun,
    BacktestRunRepository,
)
from pqp.services.result import (
    ContractStatus,
    ServiceResult,
    Trust,
    not_configured,
    unique,
)
from pqp.services.shapes import JSON, num, plain
from pqp.services.status_map import map_status
from pqp.services.timepoint import check_not_future

Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class RuleRequest:
    signal: str
    op: str
    threshold: float


@dataclass(frozen=True, slots=True)
class StrategyRequest:
    strategy_id: str
    version: str
    rules: tuple[RuleRequest, ...]
    rank_by: str | None = None
    max_positions: int = 10
    rebalance_every: int = 21


@dataclass(frozen=True, slots=True)
class CostRequest:
    commission_bps: float = 1.0
    commission_per_share: float = 0.0
    commission_min: float = 0.0
    slippage_bps: float = 5.0
    half_spread_bps: float = 5.0
    impact_coeff: float = 0.1
    max_participation: float | None = 0.10


@dataclass(frozen=True, slots=True)
class BacktestRequest:
    strategy: StrategyRequest
    start: date
    end: date
    costs: CostRequest | None = None


def _drawdown(equity: tuple[float, ...]) -> list[float | None]:
    out: list[float | None] = []
    peak = 0.0
    for v in equity:
        peak = max(peak, v)
        out.append(num(v / peak - 1) if peak > 0 else None)
    return out


class BacktestService:
    def __init__(
        self,
        datasets: BacktestDatasetRepository,
        runs: BacktestRunRepository,
        clock: Clock,
        code_version: str | None = None,
    ) -> None:
        self._datasets, self._runs, self._clock = datasets, runs, clock
        self._code_version = code_version

    def submit(self, req: BacktestRequest, owner_id: str) -> ServiceResult[JSON]:
        now = self._clock()
        check_not_future(req.end, self._clock, "end")  # no simulation past the server clock
        data = self._datasets.get()
        if data is None:
            return not_configured(now)
        try:
            s = req.strategy
            spec = StrategySpec(
                s.strategy_id,
                s.version,
                tuple(Rule(r.signal, r.op, r.threshold) for r in s.rules),
                s.rank_by,
                s.max_positions,
                s.rebalance_every,
                allow_unverified=False,
            )  # Phase 6 DISABLED, not a parameter
            c = req.costs or CostRequest()
            costs = CostModel(
                "request",
                "cost-v1",
                c.commission_bps,
                c.commission_per_share,
                c.commission_min,
                c.slippage_bps,
                c.half_spread_bps,
                c.impact_coeff,
                c.max_participation,
            )
        except ValueError as exc:
            return ServiceResult(ContractStatus.INVALID_INPUT, None, as_of=now, errors=(str(exc),))
        cfg = BacktestConfig(req.start, req.end)
        result = run_backtest(spec, data, costs, cfg)
        record = build_record(result, spec, costs, cfg, now, self._code_version)
        run_id = uuid.uuid4().hex
        trust = Trust.UNVERIFIED if result.unverified_inputs_used else Trust.VERIFIED
        run = BacktestRun(
            run_id,
            owner_id,
            now,
            map_status("phase7.status", result.status).value,
            trust.value,
            (f"backtest-dataset:{result.data_fingerprint[:16]}",),
            unique(result.warnings),
            _view(run_id, spec, costs, cfg, result),
            record,
        )
        self._runs.add(run)
        return self._result(run, {"run_id": run.run_id, "status": result.status.value})

    def _result(self, run: BacktestRun, value: JSON) -> ServiceResult[JSON]:
        return ServiceResult(
            ContractStatus(run.status),
            value,
            Trust(run.trust),
            run.created_at,
            None,
            run.sources,
            run.flags,
        )

    def get(self, run_id: str, owner_id: str) -> ServiceResult[JSON]:
        run = self._runs.get(run_id, owner_id)
        if run is None:  # unknown OR another owner's run: indistinguishable (no enumeration)
            raise NotFoundError("backtest run", run_id)
        return self._result(run, dict(run.view))


def _view(
    run_id: str, spec: StrategySpec, costs: CostModel, cfg: BacktestConfig, r: BacktestResult
) -> JSON:
    m = r.metrics
    dates = [d.isoformat() for d in r.sessions]
    return {
        "run_id": run_id,
        "equity": [{"date": d, "value": num(v)} for d, v in zip(dates, r.equity, strict=True)],
        "drawdown": [
            {"date": d, "value": v} for d, v in zip(dates, _drawdown(r.equity), strict=True)
        ],
        "metrics": {
            "cagr": num(m.cagr) if m else None,
            "volatility": num(m.volatility) if m else None,
            "sharpe": num(m.sharpe) if m else None,
            "max_drawdown": num(m.max_drawdown) if m else None,
            "win_rate": num(m.win_rate) if m else None,
            "trades": m.trade_count if m else len(r.trades),
        },
        "trades": [plain(asdict(t)) for t in r.trades],
        "parameters": plain(
            {
                "strategy": spec.snapshot(),
                "period": [cfg.start, cfg.end],
                "fill": cfg.fill.value,
                "initial_cash": cfg.initial_cash,
                "costs": costs.snapshot(),
                "spec_fingerprint": r.spec_fingerprint,
                "data_fingerprint": r.data_fingerprint,
            }
        ),
        "out_of_sample": None,
        "warnings": list(r.warnings),
    }
