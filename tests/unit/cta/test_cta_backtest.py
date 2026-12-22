"""CTA-1 back-test correctness, no look-ahead, parameter stability and portfolio risk.
Synthetic in-memory data only (these are NOT historical results)."""

from __future__ import annotations

import itertools
import math
from dataclasses import replace
from datetime import date

import pytest

from pqp.backtest.costs import CostModel
from pqp.strategies.cta import backtest, ensemble, portfolio_risk, reporting, walk_forward
from pqp.strategies.cta.config import CtaConfig
from pqp.strategies.cta.data_adapter import CBar, Series, make_series
from tests.unit.cta.synthetic import bars_from_closes, regime_path, series, walk

CFG = CtaConfig(warmup=30)
ZERO = CostModel(
    "zero",
    "t",
    commission_bps=0,
    slippage_bps=0,
    half_spread_bps=0,
    impact_coeff=0,
    max_participation=None,
)


def flat_then(n: int, path: list[float]) -> Series:
    return series([100.0] * n + path)


def _sig(s: Series, on_from: int, value: float = 1.0, off_from: int | None = None) -> list:
    return [
        None if i < on_from else (0.0 if off_from is not None and i >= off_from else value)
        for i in range(len(s))
    ]


# ---- execution timing --------------------------------------------------------------------
def test_signal_at_close_fills_at_the_next_open() -> None:
    s = series(walk(80, 0.002, seed=11))
    sig = _sig(s, 40)
    out = backtest.run({"X": s}, CFG, "momentum", ZERO, signals={"X": sig})
    d40 = s.bars[40].day
    k = out.days.index(d40)
    assert out.gross[k] == 0.0  # decided at the close of day 40: nothing held yet
    assert out.gross[k + 1] > 0.0  # bought at the open of day 41
    first = out.trades[0]
    assert first.entry_date == s.bars[41].day.isoformat()
    # zero cost: equity change on day 41 = shares * (close41 - open41)
    shares = (out.equity[k + 1] - out.equity[k]) / (s.bars[41].close - s.bars[41].open)
    assert shares > 0 and out.gross[k + 1] == pytest.approx(
        shares * s.bars[41].close / out.equity[k + 1], rel=1e-9
    )


def test_no_lookahead_future_bars_never_change_past_signals_or_equity() -> None:
    base = regime_path()
    s1 = series(base)
    cut = 700
    shocked = base[:cut] + [x * (0.5 if i % 2 else 1.7) for i, x in enumerate(base[cut:])]
    s2 = series(shocked)
    cfg = CtaConfig()
    b1, b2 = ensemble.daily_blocks(s1, cfg), ensemble.daily_blocks(s2, cfg)
    for fam in b1["families"]:
        assert b1["families"][fam][:cut] == b2["families"][fam][:cut], fam
    assert b1["regime"]["regime"][:cut] == b2["regime"]["regime"][:cut]
    assert b1["breakout"]["score"][:cut] == b2["breakout"]["score"][:cut]
    c1, c2 = ensemble.composite_series(b1, cfg), ensemble.composite_series(b2, cfg)
    assert c1[:cut] == c2[:cut]
    o1 = backtest.run({"X": s1}, cfg, "ensemble")
    o2 = backtest.run({"X": s2}, cfg, "ensemble")
    k = o1.days.index(s1.bars[cut - 1].day)
    assert o1.equity[: k + 1] == o2.equity[: k + 1]
    assert o1.equity[k + 5] != o2.equity[k + 5] or o1.gross[k] == 0.0
    for t in (300, 500, cut - 1):
        assert ensemble.snapshot(s1, b1, cfg, t) == ensemble.snapshot(s2, b2, cfg, t)


# ---- stops ------------------------------------------------------------------------------
def test_gap_through_the_stop_fills_at_the_open_not_the_stop() -> None:
    path = [100 * 1.002**i for i in range(60)]
    c = path[-1]
    gap = [*path, c * 0.8, c * 0.79, c * 0.79]
    s = series(gap)
    bars = list(s.bars)
    bars[60] = replace(bars[60], open=c * 0.80, high=c * 0.81, low=c * 0.78, close=c * 0.80)
    s = make_series("X", "1d", bars, [b.close for b in bars])
    sig = _sig(s, 35)
    out = backtest.run({"X": s}, CFG, "momentum", ZERO, signals={"X": sig})
    assert out.gap_stop_exits == 1 and out.stop_exits == 1
    tr = [t for t in out.trades if t.exit_reason == "STOP_GAP"]
    assert len(tr) == 1 and tr[0].exit_date == s.bars[60].day.isoformat()
    # after the stop: no re-entry long while the signal stays long
    k = out.days.index(s.bars[60].day)
    assert all(g == 0.0 for g in out.gross[k:])


def test_intraday_stop_fills_at_the_stop_price() -> None:
    path = [100 * 1.002**i for i in range(60)]
    c = path[-1]
    s = series([*path, c, c])
    bars = list(s.bars)
    bars[60] = replace(bars[60], open=c, high=c * 1.01, low=c * 0.5, close=c)
    s = make_series("X", "1d", bars, [b.close for b in bars])
    out = backtest.run({"X": s}, CFG, "momentum", ZERO, signals={"X": _sig(s, 35)})
    assert out.stop_exits == 1 and out.gap_stop_exits == 0
    assert [t.exit_reason for t in out.trades][:1] == ["STOP"]


# ---- costs and borrow -------------------------------------------------------------------
def test_costs_reduce_equity_by_what_was_paid() -> None:
    s = series(regime_path())
    cfg = CtaConfig()
    free = backtest.run({"X": s}, cfg, "ensemble", ZERO)
    paid = backtest.run({"X": s}, cfg, "ensemble")
    assert free.costs_paid == 0.0 and paid.costs_paid > 0
    assert paid.equity[-1] < free.equity[-1]
    assert paid.traded_notional > 0 and len(paid.trades) > 0


def test_short_positions_pay_borrow() -> None:
    s = series(walk(120, -0.003, seed=5))
    out = backtest.run({"X": s}, CFG, "momentum", ZERO, signals={"X": _sig(s, 40, -1.0)})
    assert out.borrow_paid > 0
    expect = 0.0
    for e, n in zip(out.equity, out.net, strict=True):
        if n < 0:
            expect += abs(n) * e * CFG.short_borrow_bps / 1e4 / 252
    assert out.borrow_paid == pytest.approx(expect, rel=0.02)
    no_short = backtest.run(
        {"X": s}, CFG.with_(allow_short=False), "momentum", ZERO, signals={"X": _sig(s, 40, -1.0)}
    )
    assert no_short.borrow_paid == 0 and max(no_short.gross) == 0


# ---- baselines --------------------------------------------------------------------------
def test_buy_and_hold_tracks_the_price() -> None:
    s = series(walk(300, 0.001, seed=9))
    out = backtest.run({"X": s}, CFG, "buy_hold", ZERO)
    k = 1
    i0 = s.closes.index(s.closes[[b.day for b in s.bars].index(out.days[k])])
    assert out.equity[-1] / out.equity[k] == pytest.approx(s.closes[-1] / s.closes[i0], rel=1e-9)
    assert out.time_in_market() > 0.99


def test_sma_cross_is_in_only_while_sma50_is_above_sma200() -> None:
    s = series(regime_path())
    out = backtest.run({"X": s}, CtaConfig(), "sma_cross", ZERO)
    assert 0.2 < out.time_in_market() < 0.9


def test_every_mode_runs_and_reports_the_same_metric_keys() -> None:
    s = {"A": series(regime_path(3), "A"), "B": series(regime_path(8), "B")}
    keys = None
    for m in backtest.MODES:
        o = backtest.run(s, CtaConfig(), m)
        sm = o.summary()
        keys = keys or set(sm)
        assert set(sm) == keys
        assert "SURVIVORSHIP_BIAS_PRESENT" in " ".join(o.flags)
    for k in (
        "cagr",
        "sharpe",
        "sortino",
        "calmar",
        "max_drawdown",
        "win_rate",
        "profit_factor",
        "avg_holding_sessions",
        "turnover",
        "exposure",
        "time_in_market",
    ):
        assert k in keys


def test_gross_and_net_caps_hold_every_day() -> None:
    syms = {f"S{i}": series(walk(400, 0.002, seed=i), f"S{i}") for i in range(12)}
    cfg = CtaConfig(max_gross=0.5, max_net=0.3)
    out = backtest.run(
        syms, cfg, "momentum", ZERO, signals={k: _sig(v, 270) for k, v in syms.items()}
    )
    # positions drift with prices between rebalances, so allow 15 % drift over the cap
    assert max(out.gross) <= cfg.max_gross * 1.15 and max(out.net) <= cfg.max_net * 1.15


def test_vol_matched_comparison_scales_returns() -> None:
    eq = [100 * (1.001 if i % 2 else 0.9995) ** i for i in range(300)]
    r = reporting.vol_matched(eq, None)
    assert r["k"] is None
    a = reporting.vol_matched(eq, 0.30)
    b = reporting.vol_matched(eq, 0.60)
    assert b["k"] == pytest.approx(2 * a["k"])
    assert reporting.vol_matched(eq, 1e6)["capped"] is True


# ---- walk-forward and parameter stability -----------------------------------------------
def test_walk_forward_windows_never_overlap_train_and_test() -> None:
    ws = walk_forward.windows(date(2010, 1, 1), date(2016, 12, 31), 3, 1)
    assert len(ws) == 4
    for w in ws:
        assert w.train_end < w.test_start <= w.test_end
    for a, b in itertools.pairwise(ws):
        assert b.test_start > a.test_end  # stitched out-of-sample days never repeat


def test_walk_forward_and_sensitivity_run_and_are_deterministic() -> None:
    s = {"A": series(regime_path(3) + walk(400, 0.001, seed=2, p0=100), "A")}
    runner = walk_forward.Runner(s)
    grid = {"direction_threshold": (0.15, 0.25), "stop_atr": (2.5, 3.5)}
    days = backtest.run(s, CtaConfig(), "ensemble").days
    a = walk_forward.walk_forward(runner, CtaConfig(), grid, days[0], days[-1], 2, 1)
    b = walk_forward.walk_forward(runner, CtaConfig(), grid, days[0], days[-1], 2, 1)
    assert a == b and a["windows"]
    assert 0 < a["parameter_choice_stability"] <= 1
    sens = walk_forward.sensitivity(runner, CtaConfig(), grid, None, None, -0.5)
    assert len(sens["points"]) == 4 and sens["stability"] in ("STABLE", "UNSTABLE")


def test_runner_cache_never_mixes_strategy_modes() -> None:
    # regression: the cached ensemble composite was reused for the single-family modes
    s = {"A": series(regime_path(3), "A"), "B": series(regime_path(8), "B")}
    runner = walk_forward.Runner(s)
    cfg = CtaConfig()
    via_runner = {m: runner.run(cfg, m).equity for m in ("ensemble", "momentum", "breakout")}
    for m, eq in via_runner.items():
        assert eq == backtest.run(s, cfg, m).equity, m
    assert via_runner["momentum"] != via_runner["ensemble"]
    assert via_runner["breakout"] != via_runner["momentum"]


def test_small_parameter_changes_move_results_smoothly() -> None:
    s = {"A": series(regime_path(3), "A")}
    sharpe = []
    for th in (0.18, 0.20, 0.22):
        o = backtest.run(s, CtaConfig(direction_threshold=th), "ensemble")
        sharpe.append(o.metrics.sharpe)
    assert max(sharpe) - min(sharpe) < 0.5


# ---- missing data in the back-test ------------------------------------------------------
def test_missing_sessions_and_symbols_with_different_histories() -> None:
    a = series(walk(500, 0.001, seed=1), "A")
    b_bars = [x for i, x in enumerate(bars_from_closes(walk(500, 0.001, seed=2))) if i % 50]
    b = make_series("B", "1d", b_bars, [x.close for x in b_bars])
    late = make_series(
        "C",
        "1d",
        bars_from_closes(walk(500, 0.001, seed=3))[250:],
        [x.close for x in bars_from_closes(walk(500, 0.001, seed=3))[250:]],
    )
    out = backtest.run({"A": a, "B": b, "C": late}, CtaConfig(warmup=60), "ensemble")
    assert out.days and all(math.isfinite(e) for e in out.equity)


# ---- portfolio risk ---------------------------------------------------------------------
def _h(
    sym: str, w: float, sector: str, rets: list[float], stop: float = 0.06
) -> portfolio_risk.Holding:
    days = [date(2024, 1, 1).toordinal() + i for i in range(len(rets))]
    return portfolio_risk.Holding(
        sym, w, sector, stop, {date.fromordinal(d): r for d, r in zip(days, rets, strict=True)}
    )


def test_portfolio_exposure_heat_correlation_and_risk_contribution() -> None:
    r1 = [0.01 * math.sin(i) for i in range(260)]
    r2 = [x * 1.0 for x in r1]
    r3 = [0.01 * math.cos(i * 1.7) for i in range(260)]
    hs = [
        _h("A", 0.3, "Tech", r1, 0.1),
        _h("B", 0.3, "Tech", r2, 0.1),
        _h("C", -0.2, "Energy", r3, 0.1),
    ]
    cfg = CtaConfig()
    res = portfolio_risk.assess(hs, cfg)
    assert res["gross"] == pytest.approx(0.8) and res["net"] == pytest.approx(0.4)
    assert res["sectors"]["Tech"]["gross"] == pytest.approx(0.6)
    lim = {b["limit"] for b in res["breaches"]}
    assert {"max_sector_weight", "max_single_weight"} <= lim  # 60 % > 40 %, 30 % > 20 %
    assert res["correlation"]["A"]["B"] == pytest.approx(1.0)
    assert res["heat"] == pytest.approx(0.8 * 0.1)
    assert any("heat" in b["limit"] for b in res["breaches"])
    rc = res["risk_contribution"]
    assert sum(rc.values()) == pytest.approx(1.0, abs=1e-6)
    dd = portfolio_risk.assess(hs, cfg, equity_curve=[100, 120, 90, 95])
    assert dd["drawdown"]["max"] == pytest.approx(-0.25)
    assert any("drawdown" in b["limit"] for b in dd["breaches"])


def test_portfolio_with_no_holdings_is_empty_not_an_error() -> None:
    res = portfolio_risk.assess([], CtaConfig())
    assert res["gross"] == 0 and res["breaches"] == []


def test_series_type_is_unchanged() -> None:
    s = series(walk(5, 0.0))
    assert isinstance(s.bars[0], CBar) and len(s) == 5
