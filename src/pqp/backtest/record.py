"""Reproducible back-test record (Phase 7, `record-v1.1`).

Everything needed to reproduce and audit a run: strategy id / version / fingerprint and full
parameter snapshot, data fingerprint, period, run time (as_of), PIT coverage, survivorship
assessment, benchmark, cost model, execution assumptions, code version identifier (supplied by
the caller - this package never runs git or reads files), metrics, warnings and limitations.
The report keeps six questions apart: in-sample history, out-of-sample, statistical
significance, data completeness, stability, and the uncertainty of real future results.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime

from pqp import __version__ as PACKAGE_VERSION
from pqp.backtest.costs import CostModel
from pqp.backtest.engine import VERSION as ENGINE_VERSION
from pqp.backtest.engine import BacktestConfig, BacktestResult
from pqp.backtest.strategy import StrategySpec
from pqp.backtest.types import CALIBRATION, NO_TRADING, PHASE6_DEFAULT, PHASE6_REVIEW_STATUS
from pqp.backtest.validation import WalkForwardResult

VERSION = "record-v1.1"
LIMITATIONS = (
    "historical simulation only: fills, costs and liquidity are modelled, not executed",
    "all strategy and cost parameters are UNVALIDATED priors",
    "results depend on the completeness of the supplied price, delisting and membership data",
    "past performance - in or out of sample - does not predict future returns",
)


def build_record(result: BacktestResult, spec: StrategySpec, costs: CostModel,
                 cfg: BacktestConfig, run_as_of: datetime, code_version: str | None = None,
                 walk_forward: WalkForwardResult | None = None,
                 robustness: dict[str, object] | None = None) -> dict[str, object]:  # fmt: skip
    if run_as_of.utcoffset() is None:
        raise ValueError("run_as_of must be timezone-aware")
    m = asdict(result.metrics) if result.metrics else None
    pit = dict(result.pit)
    reads = pit.get("reads_known", 0) + pit.get("reads_published_only", 0)
    return {
        "record_version": VERSION, "engine_version": ENGINE_VERSION,
        "code_version": code_version or f"pqp {PACKAGE_VERSION}",
        "run_as_of": run_as_of.isoformat(),
        "strategy": {"id": spec.strategy_id, "version": spec.version,
                     "fingerprint": spec.fingerprint(), "snapshot": spec.snapshot()},
        "data": {"fingerprint": result.data_fingerprint,
                 "period": [cfg.start.isoformat(), cfg.end.isoformat()],
                 "sessions": len(result.sessions)},
        "execution": {"fill": str(getattr(cfg.fill, "value", cfg.fill)),
                      "initial_cash": cfg.initial_cash,
                      "risk_free": cfg.risk_free, "long_only": True, "equal_weight": True,
                      "allow_incomplete_actions": cfg.allow_incomplete_actions,
                      "allow_incomplete_benchmark": cfg.allow_incomplete_benchmark},
        "cost_model": costs.snapshot(),
        "benchmark": {"status": result.benchmark_status,
                      "used": result.benchmark_levels is not None},
        "sections": {
            "1_historical_in_sample": m,
            "2_out_of_sample": None if walk_forward is None else {
                "holdout_range": [d.isoformat() for d in walk_forward.holdout_range]
                if walk_forward.holdout_range else None,
                "holdout_params": dict(walk_forward.holdout_params or {}),
                "holdout_metrics": asdict(walk_forward.holdout_metrics)
                if walk_forward.holdout_metrics else None,
                "windows": len(walk_forward.windows), "flags": list(walk_forward.flags)},
            "3_statistical_significance": None if m is None else {
                "t_stat": m["t_stat"], "p_value": m["p_value"],
                "p_value_bonferroni": m["p_value_bonferroni"], "trials": m["trials"],
                "note": "normal approximation; serial correlation not modelled"},
            "4_data_completeness": {
                "pit": pit, "pit_complete_share": (pit.get("reads_known", 0) / reads)
                if reads else None,
                "survivorship": dict(result.survivorship),
                "unverified_inputs_used": result.unverified_inputs_used,
                "unverified_inputs": {  # T-19: the Phase 6 gate is stated, not implied
                    "allowed_by_strategy": spec.allow_unverified,
                    "used": result.unverified_inputs_used,
                    "reads_ignored": pit.get("unverified_ignored", 0),
                    "phase6_valuation_default": PHASE6_DEFAULT,
                    "phase6_valuation_review_status": PHASE6_REVIEW_STATUS,
                    "phase6_valuation_trust": "UNVERIFIED"}},
            "5_stability": robustness,
            "6_future_uncertainty": "unknown: historical and out-of-sample results do not "
                                    "guarantee or predict future performance",
        },
        "warnings": list(result.warnings), "flags": dict(result.flags),
        "limitations": list(LIMITATIONS), "calibration": CALIBRATION, "note": NO_TRADING,
    }  # fmt: skip
