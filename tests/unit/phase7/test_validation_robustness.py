"""Phase 7 walk-forward, out-of-sample and robustness (SYNTHETIC TEST DATA only)."""

from dataclasses import replace
from datetime import date

import pytest

from pqp.backtest import validation as val_mod
from pqp.backtest.costs import CostModel
from pqp.backtest.data import Dataset, SignalPoint
from pqp.backtest.engine import BacktestConfig, run_backtest
from pqp.backtest.robustness import (
    cost_sensitivity,
    failure_conditions,
    parameter_sensitivity,
    regime_breakdown,
    regimes,
    time_halves,
    universe_halves,
)
from pqp.backtest.validation import WalkForwardConfig, walk_forward
from tests.unit.phase7.fixtures import (
    SRC,
    ZERO_COST,
    bars,
    cfg,
    close_ts,
    instrument,
    momentum_spec,
    path,
    sessions,
    world,
)

DAYS = sessions()
GRID = [{"top": 1}, {"top": 2}, {"top": 3}]


def build(p):  # type: ignore[no-untyped-def]
    return momentum_spec(top=int(p["top"]), every=10)


WF = WalkForwardConfig(train_sessions=200, test_sessions=100, holdout_sessions=153)


def test_walk_forward_windows_are_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[date, date, date]] = []  # (cfg.start, cfg.end, last bar in dataset)
    orig = run_backtest

    def spy(spec, data, costs, c):  # type: ignore[no-untyped-def]
        calls.append((c.start, c.end, max(b.session for b in data.bars)))
        return orig(spec, data, costs, c)

    monkeypatch.setattr(val_mod, "run_backtest", spy)
    res = walk_forward(build, GRID, world(n=4), ZERO_COST, DAYS[0], DAYS[-1], WF)
    assert len(res.windows) == 4 and res.total_trials == 4 * len(GRID)
    for _start, c_end, last_bar in calls:
        assert last_bar <= c_end  # no data after the evaluated period exists in the dataset
    for w in res.windows:
        assert w.train[1] < w.test[0]
        assert res.holdout_range is not None and w.test[1] < res.holdout_range[0]
    holdout_calls = [c for c in calls if res.holdout_range and c[0] == res.holdout_range[0]]
    assert len(holdout_calls) == 1  # the holdout is evaluated exactly once


def test_selection_ignores_test_window_information() -> None:
    """Changing everything AFTER a training window cannot change that window's choice."""
    w = world(n=4)
    a = walk_forward(build, GRID, w, ZERO_COST, DAYS[0], DAYS[-1], WF)
    first_train_end = a.windows[0].train[1]
    flipped = Dataset(w.calendar_code, w.bars, w.instruments, w.universe,
                      [s if s.observation_date <= first_train_end else replace(s, value=-s.value)
                       for s in w.signals], (), w.benchmark)  # fmt: skip
    b = walk_forward(build, GRID, flipped, ZERO_COST, DAYS[0], DAYS[-1], WF)
    assert a.windows[0].chosen == b.windows[0].chosen
    assert a.windows[0].train_metric == b.windows[0].train_metric


def _regime_flip_world() -> Dataset:
    """Signal predicts returns in the first half, then the relationship reverses."""
    days = DAYS
    insts, all_bars, sigs = [], [], []
    half = len(days) // 2
    for k in range(4):
        inst = k + 1
        good = 0.002 if k < 2 else -0.001
        closes = path(len(days), 0.0, 0.004, 50 + k)
        closes = [c * (1 + good) ** i if i < half else c * (1 + good) ** half
                  * (1 - good) ** (i - half) for i, c in enumerate(closes)]  # fmt: skip
        all_bars += bars(inst, days, closes)
        sigs += [SignalPoint(inst, "momentum", 1.0 if k < 2 else -1.0, d, close_ts(d), None,
                             "v1", SRC) for d in days]  # fmt: skip
        insts.append(instrument(inst))
    w = world(n=4)
    return Dataset("NYSE", all_bars, insts, w.universe, sigs)


def test_overfitting_and_decay_detected() -> None:
    cfg_ = WalkForwardConfig(train_sessions=150, test_sessions=150, holdout_sessions=0)
    res = walk_forward(build, [{"top": 2}], _regime_flip_world(), ZERO_COST, DAYS[0], DAYS[-1],
                       cfg_)  # fmt: skip
    assert any(f.startswith("OVERFIT_SUSPECTED") for f in res.flags)
    assert any(f.startswith("STRATEGY_DECAY") for f in res.flags)
    assert "NO_HOLDOUT: no untouched out-of-sample segment" in res.flags


def test_holdout_too_short_and_insufficient_windows() -> None:
    short = WalkForwardConfig(train_sessions=600, test_sessions=100, holdout_sessions=40)
    res = walk_forward(build, GRID, world(n=3), ZERO_COST, DAYS[0], DAYS[-1], short)
    assert any(f.startswith("HOLDOUT_TOO_SHORT") for f in res.flags)
    assert any(f.startswith("INSUFFICIENT_WINDOWS") for f in res.flags)
    assert res.holdout_metrics is not None and res.holdout_metrics.trials == res.total_trials
    with pytest.raises(ValueError):
        walk_forward(build, [], world(n=3), ZERO_COST, DAYS[0], DAYS[-1], short)


def test_regimes_use_only_past_data() -> None:
    lv = [100 * (1.002**i) for i in range(200)]
    base = regimes(lv)
    changed = regimes(lv[:120] + [x * 0.3 for x in lv[120:]])
    assert base[:120] == changed[:120]
    assert base[0] == (None, None) and base[150][0] == "BULL"
    down = regimes([100 * (0.997**i) for i in range(100)])
    assert down[80][0] == "BEAR"


def test_regime_breakdown_and_failure_conditions() -> None:
    r = run_backtest(momentum_spec(), world(n=4), ZERO_COST, cfg())
    rb = regime_breakdown(r)
    assert rb is not None and {x.label for x in rb} == {"BULL", "BEAR", "SIDEWAYS", "HIGH_VOL",
                                                        "LOW_VOL"}  # fmt: skip
    assert sum(x.sessions for x in rb if x.label in ("BULL", "BEAR", "SIDEWAYS")) == (
        len(r.equity) - 1 - 60)  # fmt: skip
    fc = failure_conditions(rb, 2.0, None)
    assert any("2.0x the assumed trading costs" in f for f in fc)
    assert regime_breakdown(run_backtest(momentum_spec(), world(n=4, benchmark=False),
                                         ZERO_COST, cfg())) is None  # fmt: skip


def test_cost_sensitivity_and_breakeven() -> None:
    rows, breakeven = cost_sensitivity(momentum_spec(every=1), world(n=4, drifts=[0.0004] * 4),
                                       CostModel(), cfg(DAYS[0], DAYS[300]))  # fmt: skip
    trs = [tr for _, tr in rows]
    assert all(trs[i] >= trs[i + 1] for i in range(len(trs) - 1))  # type: ignore[operator]
    assert breakeven is not None


def test_parameter_universe_and_time_robustness() -> None:
    w = world(n=6)
    sens = parameter_sensitivity(build, GRID, w, ZERO_COST, cfg())
    assert len(sens.results) == 3 and sens.best is not None and sens.worst is not None
    assert sens.worst <= sens.median <= sens.best  # type: ignore[operator]
    halves = universe_halves(momentum_spec(), w, ZERO_COST, cfg())
    assert set(halves) == {"even_half", "odd_half"} and None not in halves.values()
    th = time_halves(momentum_spec(), w, ZERO_COST, DAYS, BacktestConfig(DAYS[0], DAYS[-1]))
    assert set(th) == {"first_half", "second_half"}
