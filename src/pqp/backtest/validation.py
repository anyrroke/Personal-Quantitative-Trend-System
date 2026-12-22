"""Walk-forward and out-of-sample validation (Phase 7, `validation-v1.1`).

Sessions are split into consecutive windows; for each window the parameter set is chosen ONLY
from back-tests over the training window run on `data.until(train_end)` (no bar, signal or
action after train_end exists in that dataset), then evaluated once on the following test
window. A final holdout (the last `holdout_sessions`) is excluded from every window and is
evaluated exactly once with the parameter set chosen most often - it is the only result
reported as out-of-sample holdout performance.

Reported per window: chosen params, train / test metric, degradation; overall: number of
configurations tried (multiple testing), Bonferroni-adjusted p-value on the holdout, decay
across windows, and flags (OVERFIT_SUSPECTED, INSUFFICIENT_WINDOWS, HOLDOUT_TOO_SHORT ...).

The configuration is validated before any window is built (remediation P1-D): a zero / negative
window or step, a negative holdout, start after end or an unknown objective raise ValueError
immediately - never an endless loop or an obscure index error. The default step (= test window)
applies only when `step_sessions is None`; an explicit 0 is rejected, not defaulted.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import date

from pqp.backtest.costs import CostModel
from pqp.backtest.data import Dataset
from pqp.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from pqp.backtest.metrics import Metrics
from pqp.backtest.strategy import StrategySpec
from pqp.backtest.types import Fill
from pqp.calendar import get_calendar

VERSION = "validation-v1.1"
Params = Mapping[str, object]
Builder = Callable[[Params], StrategySpec]
# objectives: the performance metrics (float | None); counts and flags are not objectives
OBJECTIVES = frozenset(f.name for f in fields(Metrics) if f.type == "float | None")


def check_objective(objective: object) -> None:
    if not isinstance(objective, str) or objective not in OBJECTIVES:
        raise ValueError(f"unsupported objective {objective!r}; supported Metrics fields: "
                         f"{sorted(OBJECTIVES)}")  # fmt: skip


def _check_int(name: str, v: object, minimum: int) -> None:
    if not isinstance(v, int) or isinstance(v, bool) or v < minimum:
        raise ValueError(f"WalkForwardConfig.{name} must be an integer >= {minimum}, got {v!r}")


@dataclass(frozen=True, slots=True)
class WalkForwardConfig:
    train_sessions: int
    test_sessions: int
    step_sessions: int | None = None  # default = test_sessions (non-overlapping tests)
    holdout_sessions: int = 0
    objective: str = "sharpe"  # any Metrics field; None values rank last
    fill: Fill = Fill.NEXT_OPEN
    min_holdout_sessions: int = 126

    def __post_init__(self) -> None:
        _check_int("train_sessions", self.train_sessions, 1)
        _check_int("test_sessions", self.test_sessions, 1)
        if self.step_sessions is not None:
            _check_int("step_sessions", self.step_sessions, 1)
        _check_int("holdout_sessions", self.holdout_sessions, 0)
        _check_int("min_holdout_sessions", self.min_holdout_sessions, 0)
        check_objective(self.objective)
        if not isinstance(self.fill, Fill):
            raise ValueError(f"WalkForwardConfig.fill must be a Fill, got {self.fill!r}")

    @property
    def step(self) -> int:
        """Default step = test window, only when step_sessions is None (0 is never a default)."""
        return self.test_sessions if self.step_sessions is None else self.step_sessions


@dataclass(frozen=True, slots=True)
class WindowResult:
    train: tuple[date, date]
    test: tuple[date, date]
    chosen: Params
    train_metric: float | None
    test_metric: float | None
    trials: int
    degradation: float | None  # test - train


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    windows: tuple[WindowResult, ...]
    holdout_range: tuple[date, date] | None
    holdout_params: Params | None
    holdout_metrics: Metrics | None
    total_trials: int
    decay_slope: float | None  # least-squares slope of test metric over window index
    flags: tuple[str, ...]
    objective: str
    version: str = VERSION


def _metric(r: BacktestResult, objective: str) -> float | None:
    if r.metrics is None:
        return None
    v = getattr(r.metrics, objective)
    return float(v) if isinstance(v, (int, float)) else None


def _slope(ys: Sequence[float]) -> float | None:
    n = len(ys)
    if n < 2:
        return None
    xm, ym = (n - 1) / 2, sum(ys) / n
    den = sum((i - xm) ** 2 for i in range(n))
    return sum((i - xm) * (y - ym) for i, y in enumerate(ys)) / den


def walk_forward(build: Builder, grid: Sequence[Params], data: Dataset, costs: CostModel,
                 start: date, end: date, cfg: WalkForwardConfig) -> WalkForwardResult:  # fmt: skip
    if not grid:
        raise ValueError("empty parameter grid")
    if not isinstance(cfg, WalkForwardConfig):
        raise ValueError("cfg must be a WalkForwardConfig")
    WalkForwardConfig.__post_init__(cfg)  # re-validate (frozen, but object.__setattr__ exists)
    if start > end:
        raise ValueError(f"walk-forward start {start} is after end {end}")
    days = [s.session_date for s in get_calendar(data.calendar_code).sessions(start, end)]
    flags: list[str] = []
    if cfg.holdout_sessions >= len(days):  # R7-05: negative slicing would wrap around
        raise ValueError(f"holdout_sessions {cfg.holdout_sessions} >= {len(days)} sessions")
    holdout = days[len(days) - cfg.holdout_sessions :] if cfg.holdout_sessions else []
    usable = days[: len(days) - cfg.holdout_sessions] if cfg.holdout_sessions else days
    step = cfg.step
    windows: list[WindowResult] = []
    picks: Counter[int] = Counter()
    trials = 0
    i = 0
    while i + cfg.train_sessions + cfg.test_sessions <= len(usable):
        tr = usable[i : i + cfg.train_sessions]
        te = usable[i + cfg.train_sessions : i + cfg.train_sessions + cfg.test_sessions]
        assert tr[-1] < te[0]  # train and test never overlap
        train_data = data.until(tr[-1])  # nothing after train_end exists for selection
        scores: list[tuple[float, int]] = []
        for k, params in enumerate(grid):
            r = run_backtest(build(params), train_data, costs,
                             BacktestConfig(tr[0], tr[-1], fill=cfg.fill))  # fmt: skip
            trials += 1
            m = _metric(r, cfg.objective)
            scores.append((m if m is not None else float("-inf"), -k))
        best_score, neg_k = max(scores)
        k = -neg_k
        picks[k] += 1
        test_r = run_backtest(build(grid[k]), data.until(te[-1]), costs,
                              BacktestConfig(te[0], te[-1], fill=cfg.fill))  # fmt: skip
        tm = _metric(test_r, cfg.objective)
        trm = best_score if best_score != float("-inf") else None
        windows.append(
            WindowResult(
                (tr[0], tr[-1]),
                (te[0], te[-1]),
                grid[k],
                trm,
                tm,
                len(grid),
                None if tm is None or trm is None else tm - trm,
            )
        )
        i += step
    if len(windows) < 2:
        flags.append(f"INSUFFICIENT_WINDOWS: {len(windows)}")
    deg = [w for w in windows if w.degradation is not None and w.train_metric is not None]
    if (
        deg
        and sum(
            1
            for w in deg
            if w.test_metric is not None
            and w.train_metric is not None
            and (w.test_metric < 0.5 * w.train_metric or (w.train_metric > 0 > w.test_metric))
        )
        > len(deg) / 2
    ):
        flags.append("OVERFIT_SUSPECTED: test performance falls well below training in most "
                     "windows")  # fmt: skip
    slope = _slope([w.test_metric for w in windows if w.test_metric is not None])
    if slope is not None and slope < 0:
        flags.append("STRATEGY_DECAY: test metric declines across windows")
    h_params = h_metrics = None
    h_range = None
    if holdout:
        h_range = (holdout[0], holdout[-1])
        if len(holdout) < cfg.min_holdout_sessions:
            flags.append(f"HOLDOUT_TOO_SHORT: {len(holdout)} < {cfg.min_holdout_sessions}")
        if picks:
            k = sorted(picks.items(), key=lambda x: (-x[1], x[0]))[0][0]
            h_params = grid[k]
            hr = run_backtest(build(grid[k]), data.until(holdout[-1]), costs,
                              BacktestConfig(holdout[0], holdout[-1], fill=cfg.fill,
                                             trials=max(trials, 1)))  # fmt: skip
            h_metrics = hr.metrics
    else:
        flags.append("NO_HOLDOUT: no untouched out-of-sample segment")
    return WalkForwardResult(tuple(windows), h_range, h_params, h_metrics, trials, slope,
                             tuple(flags), cfg.objective)  # fmt: skip
