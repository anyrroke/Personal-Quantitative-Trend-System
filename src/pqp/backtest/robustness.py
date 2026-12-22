"""Robustness testing (Phase 7, `robustness-v1.1`).

* parameter sensitivity over a grid (spread of the objective, share of positive results);
* market environments: each session classified point-in-time from the benchmark (trailing 60
  sessions: > +5% BULL, < -5% BEAR, else SIDEWAYS; trailing 20-session volatility vs the
  expanding median of past values: HIGH_VOL / LOW_VOL) - only past data is used;
* cost assumptions (multipliers of the cost model) and the break-even multiplier;
* different stock samples (deterministic halves of the universe) and time windows (halves);
* failure conditions: environments / costs / parameters with negative results.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from statistics import median, stdev

from pqp.backtest.costs import CostModel
from pqp.backtest.data import Dataset
from pqp.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from pqp.backtest.strategy import StrategySpec
from pqp.backtest.validation import Builder, Params, _metric, check_objective

VERSION = "robustness-v1.1"
TREND_WINDOW, TREND_BAND, VOL_WINDOW = 60, 0.05, 20


@dataclass(frozen=True, slots=True)
class Sensitivity:
    results: tuple[tuple[Params, float | None], ...]
    best: float | None
    worst: float | None
    median: float | None
    share_positive: float | None


def parameter_sensitivity(build: Builder, grid: Sequence[Params], data: Dataset,
                          costs: CostModel, cfg: BacktestConfig,
                          objective: str = "sharpe") -> Sensitivity:  # fmt: skip
    check_objective(objective)
    res = tuple((p, _metric(run_backtest(build(p), data, costs, cfg), objective)) for p in grid)
    vals = [v for _, v in res if v is not None]
    return Sensitivity(res, max(vals) if vals else None, min(vals) if vals else None,
                       median(vals) if vals else None,
                       sum(1 for v in vals if v > 0) / len(vals) if vals else None)  # fmt: skip


def regimes(levels: Sequence[float]) -> list[tuple[str | None, str | None]]:
    """(trend, vol) label per session from benchmark levels, using only past values."""
    out: list[tuple[str | None, str | None]] = []
    vols: list[float] = []
    for i in range(len(levels)):
        trend = None
        if i >= TREND_WINDOW and levels[i - TREND_WINDOW] > 0:
            r = levels[i] / levels[i - TREND_WINDOW] - 1
            trend = "BULL" if r > TREND_BAND else "BEAR" if r < -TREND_BAND else "SIDEWAYS"
        vol = None
        if i >= VOL_WINDOW:
            rets = [levels[j] / levels[j - 1] - 1 for j in range(i - VOL_WINDOW + 1, i + 1)]
            v = stdev(rets)
            if vols:
                vol = "HIGH_VOL" if v > median(vols) else "LOW_VOL"
            vols.append(v)
        out.append((trend, vol))
    return out


@dataclass(frozen=True, slots=True)
class RegimeStats:
    label: str
    sessions: int
    compounded_return: float | None


def regime_breakdown(result: BacktestResult) -> tuple[RegimeStats, ...] | None:
    """None when the run's benchmark is unavailable (`result.benchmark_status`): the regime labels
    use exactly the PIT benchmark series of the run (data.benchmark_levels), never raw points."""
    if result.benchmark_levels is None or len(result.equity) < 2:
        return None
    labels = regimes(result.benchmark_levels)
    acc: dict[str, list[float]] = {}
    for i in range(1, len(result.equity)):
        r = result.equity[i] / result.equity[i - 1] - 1
        for lab in labels[i - 1]:  # regime known at the previous close
            if lab is not None:
                acc.setdefault(lab, []).append(r)
    out = []
    for lab in ("BULL", "BEAR", "SIDEWAYS", "HIGH_VOL", "LOW_VOL"):
        rs = acc.get(lab, [])
        g = 1.0
        for r in rs:
            g *= 1 + r
        out.append(RegimeStats(lab, len(rs), g - 1 if rs else None))
    return tuple(out)


def cost_sensitivity(spec: StrategySpec, data: Dataset, costs: CostModel, cfg: BacktestConfig,
                     multipliers: Sequence[float] = (0.0, 0.5, 1.0, 2.0, 3.0, 5.0)
                     ) -> tuple[tuple[tuple[float, float | None], ...], float | None]:  # fmt: skip
    rows = []
    for k in multipliers:
        r = run_backtest(spec, data, costs.scaled(k), cfg)
        rows.append((k, r.metrics.total_return if r.metrics else None))
    breakeven = next((k for k, tr in rows if tr is not None and tr <= 0), None)
    return tuple(rows), breakeven


def universe_halves(spec: StrategySpec, data: Dataset, costs: CostModel,
                    cfg: BacktestConfig) -> Mapping[str, float | None]:  # fmt: skip
    ids = sorted({m.instrument_id for m in data.universe.members})
    a, b = set(ids[0::2]), set(ids[1::2])
    out: dict[str, float | None] = {}
    for name, part in (("even_half", a), ("odd_half", b)):
        r = run_backtest(spec, data.restrict(part), costs, cfg)
        out[name] = r.metrics.total_return if r.metrics else None
    return out


def time_halves(spec: StrategySpec, data: Dataset, costs: CostModel, sessions: Sequence[date],
                cfg: BacktestConfig) -> Mapping[str, float | None]:  # fmt: skip
    mid = len(sessions) // 2
    out: dict[str, float | None] = {}
    for name, (s, e) in (("first_half", (sessions[0], sessions[mid - 1])),
                         ("second_half", (sessions[mid], sessions[-1]))):  # fmt: skip
        # same config (incl. the PIT policies for actions / benchmark), only the period changes
        r = run_backtest(spec, data.until(e), costs, replace(cfg, start=s, end=e))
        out[name] = r.metrics.total_return if r.metrics else None
    return out


def failure_conditions(regime_stats: Sequence[RegimeStats] | None,
                       breakeven_multiplier: float | None,
                       sensitivity: Sensitivity | None) -> tuple[str, ...]:  # fmt: skip
    out: list[str] = []
    for r in regime_stats or ():
        if r.compounded_return is not None and r.compounded_return < 0:
            out.append(f"loses money in {r.label} sessions ({r.compounded_return:.2%})")
    if breakeven_multiplier is not None:
        out.append(f"total return <= 0 at {breakeven_multiplier}x the assumed trading costs")
    if sensitivity is not None:
        bad = [p for p, v in sensitivity.results if v is not None and v < 0]
        if bad:
            out.append(f"{len(bad)} of {len(sensitivity.results)} parameter sets have a negative "
                       "objective")  # fmt: skip
    return tuple(out)
