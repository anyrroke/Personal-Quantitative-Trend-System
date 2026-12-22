"""6 Walk-forward, out-of-sample and parameter sensitivity (`cta-wf-v1`).

Walk-forward: rolling windows (train `train_years`, test `test_years`, step = test). For each
window the parameter set is chosen ONLY from back-tests over the training window (objective:
Calmar, then Sharpe - drawdown-aware, not raw return), then run unchanged on the following test
window. Test windows never overlap and are stitched into one out-of-sample equity curve.
Signals at bar t only use bars <= t, so simulating a later window with the full series is not a
leak; the train/test split only governs which data choose the parameters.

Parameter sensitivity: the full-period result of every grid point, with the spread of Sharpe /
Calmar / max drawdown and the share of grid points that beat buy-and-hold on drawdown. A
strategy whose result depends on one narrow parameter choice is flagged UNSTABLE."""

from __future__ import annotations

import itertools
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pqp.backtest.costs import CostModel
from pqp.backtest.metrics import compute
from pqp.strategies.cta import backtest, ensemble
from pqp.strategies.cta.config import CtaConfig
from pqp.strategies.cta.data_adapter import Series

VERSION = "cta-wf-v1"
DEFAULT_GRID: dict[str, Sequence[Any]] = {
    "direction_threshold": (0.15, 0.25),
    "stop_atr": (2.5, 3.5),
    "breakout_slow": (40, 55),
}


@dataclass(frozen=True, slots=True)
class Window:
    train_start: date
    train_end: date
    test_start: date
    test_end: date


def grid_configs(base: CtaConfig, grid: Mapping[str, Sequence[Any]]) -> list[CtaConfig]:
    keys = list(grid)
    return [
        base.with_(**dict(zip(keys, vals, strict=True)))
        for vals in itertools.product(*(grid[k] for k in keys))
    ]


def _add_years(d: date, y: int) -> date:
    try:
        return d.replace(year=d.year + y)
    except ValueError:
        return d.replace(year=d.year + y, day=28)


def windows(first: date, last: date, train_years: int, test_years: int) -> list[Window]:
    out = []
    ts = first
    while True:
        te = _add_years(ts, train_years)
        xe = _add_years(te, test_years)
        if te >= last:
            break
        # both ends are inclusive in backtest.run: train ends the day before the test starts,
        # and a test ends the day before the next one starts (no shared day, no leak)
        out.append(Window(ts, te - timedelta(days=1), te, min(xe - timedelta(days=1), last)))
        if xe >= last:
            break
        ts = _add_years(ts, test_years)
    return out


def _objective(out: backtest.BacktestOut) -> tuple[float, float]:
    m = out.metrics
    if m is None:
        return (-1e9, -1e9)
    return (m.calmar if m.calmar is not None else -1e9, m.sharpe if m.sharpe is not None else -1e9)


class Runner:
    """Caches daily blocks + composites per signal-relevant parameter set."""

    def __init__(self, series: Mapping[str, Series], costs: CostModel = backtest.DEFAULT_COSTS):
        self.series = series
        self.costs = costs
        self._cache: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}

    def run(
        self,
        cfg: CtaConfig,
        mode: str = "ensemble",
        start: date | None = None,
        end: date | None = None,
    ) -> backtest.BacktestOut:
        key = cfg.params_hash()
        if key not in self._cache:
            blocks = {s: ensemble.daily_blocks(x, cfg) for s, x in self.series.items()}
            self._cache[key] = (blocks, {})
        blocks, composites = self._cache[key]
        sigs = None
        if mode == "ensemble":  # only the ensemble needs the (cached) composite signal
            if not composites:
                composites.update({s: ensemble.composite_series(b, cfg) for s, b in blocks.items()})
            sigs = composites
        return backtest.run(
            self.series, cfg, mode, self.costs, start, end, blocks=blocks, signals=sigs
        )


def walk_forward(
    runner: Runner,
    base: CtaConfig,
    grid: Mapping[str, Sequence[Any]],
    first: date,
    last: date,
    train_years: int = 3,
    test_years: int = 1,
    mode: str = "ensemble",
) -> dict[str, Any]:
    cfgs = grid_configs(base, grid)
    rows: list[dict[str, Any]] = []
    oos: list[float] = []
    fixed: list[float] = []
    for w in windows(first, last, train_years, test_years):
        scored = [(_objective(runner.run(c, mode, w.train_start, w.train_end)), c) for c in cfgs]
        best = max(scored, key=lambda x: x[0])[1]
        test = runner.run(best, mode, w.test_start, w.test_end)
        ref = runner.run(base, mode, w.test_start, w.test_end)
        chosen = {k: getattr(best, k) for k in grid}
        rows.append(
            {
                "train": [w.train_start.isoformat(), w.train_end.isoformat()],
                "test": [w.test_start.isoformat(), w.test_end.isoformat()],
                "chosen": chosen,
                "test_summary": test.summary(),
                "default_params_test_summary": ref.summary(),
            }
        )
        for src, dst in ((test.equity, oos), (ref.equity, fixed)):
            if not src:
                continue
            scale = (dst[-1] / src[0]) if dst else 1.0
            dst.extend(e * scale for e in (src[1:] if dst else src))
    m = compute(oos, []) if len(oos) > 1 else None
    mf = compute(fixed, []) if len(fixed) > 1 else None
    chosen_sets = [tuple(sorted(r["chosen"].items())) for r in rows]
    stability = (
        max(chosen_sets.count(c) for c in set(chosen_sets)) / len(chosen_sets)
        if chosen_sets
        else None
    )
    return {
        "version": VERSION,
        "mode": mode,
        "grid": {k: list(v) for k, v in grid.items()},
        "train_years": train_years,
        "test_years": test_years,
        "windows": rows,
        "out_of_sample": _msum(m),
        "out_of_sample_default_params": _msum(mf),
        "parameter_choice_stability": stability,
        "note": "parameters chosen on each training window only (Calmar, then Sharpe); test "
        "windows stitched; trade-level stats are in the per-window summaries",
    }


def _msum(m: Any) -> dict[str, Any] | None:
    if m is None:
        return None
    return {
        "cagr": m.cagr,
        "sharpe": m.sharpe,
        "sortino": m.sortino,
        "calmar": m.calmar,
        "max_drawdown": m.max_drawdown,
        "volatility": m.volatility,
        "total_return": m.total_return,
        "sessions": m.observations,
    }


def sensitivity(
    runner: Runner,
    base: CtaConfig,
    grid: Mapping[str, Sequence[Any]],
    start: date | None,
    end: date | None,
    benchmark_mdd: float | None = None,
    mode: str = "ensemble",
) -> dict[str, Any]:
    rows = []
    for c in grid_configs(base, grid):
        o = runner.run(c, mode, start, end)
        rows.append({"params": {k: getattr(c, k) for k in grid}, **o.summary()})
    sh = [r["sharpe"] for r in rows if r["sharpe"] is not None]
    ca = [r["calmar"] for r in rows if r["calmar"] is not None]
    dd = [r["max_drawdown"] for r in rows if r["max_drawdown"] is not None]
    spread = (max(sh) - min(sh)) if len(sh) > 1 else None
    better_dd = (
        sum(1 for x in dd if benchmark_mdd is not None and x > benchmark_mdd) / len(dd)
        if dd and benchmark_mdd is not None
        else None
    )
    unstable = bool(sh) and (min(sh) < 0 < max(sh) or (spread is not None and spread > 0.5))
    return {
        "version": VERSION,
        "mode": mode,
        "grid": {k: list(v) for k, v in grid.items()},
        "points": rows,
        "sharpe": {
            "min": min(sh) if sh else None,
            "max": max(sh) if sh else None,
            "median": statistics.median(sh) if sh else None,
            "spread": spread,
        },
        "calmar_median": statistics.median(ca) if ca else None,
        "max_drawdown_worst": min(dd) if dd else None,
        "share_better_drawdown_than_buy_hold": better_dd,
        "stability": "UNSTABLE" if unstable else "STABLE",
        "rule": "UNSTABLE when Sharpe changes sign across the grid or spreads > 0.5",
    }
