"""Phase 7 back-test engine (SYNTHETIC TEST DATA only). Simulation only - nothing is executed."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from pqp.backtest import data as data_mod
from pqp.backtest.costs import CostModel
from pqp.backtest.data import Bar, CorporateAction, Dataset, Instrument, SignalPoint
from pqp.backtest.engine import BacktestResult, run_backtest
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import Fill, Status, Trust, finite
from tests.unit.phase7.fixtures import (
    ALWAYS,
    COSTLY,
    SRC,
    ZERO_COST,
    bars,
    cfg,
    close_ts,
    instrument,
    momentum_spec,
    sessions,
    single_stock,
    world,
)

DAYS = sessions()
HOLD = replace(ALWAYS, rebalance_every=100_000)  # decide once (first session), then hold


def run1(data: Dataset, n: int, spec: StrategySpec = HOLD, costs: CostModel = ZERO_COST,
         **kw: Any) -> BacktestResult:  # fmt: skip
    return run_backtest(spec, data, costs, cfg(DAYS[0], DAYS[n - 1], **kw))


def test_buy_and_hold_zero_cost_exact() -> None:
    closes = [100.0] * 5 + [110.0] * 5
    r = run1(single_stock(closes), 10)
    assert r.status is Status.OK and r.orders[0].session == DAYS[1].isoformat()
    assert r.orders[0].filled == 9950 and r.orders[0].price == 100.0  # next open, 0.5% buffer
    assert r.equity[-1] == pytest.approx(5000 + 9950 * 110)


def test_no_future_signal_ever_reaches_a_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[object, object]] = []
    orig = data_mod.Dataset.query

    def spy(self, inst, names, t, **kw):  # type: ignore[no-untyped-def]
        q = orig(self, inst, names, t, **kw)
        seen.extend((v.point, t) for v in q.values.values())
        return q

    monkeypatch.setattr(data_mod.Dataset, "query", spy)
    r = run_backtest(momentum_spec(every=5), world(n=4), ZERO_COST, cfg())
    assert r.status is Status.OK and seen
    for p, t in seen:
        assert isinstance(p, SignalPoint) and isinstance(t, datetime) and p.known_at is not None
        assert p.known_at <= t and p.observation_date <= t.date()


def test_future_data_cannot_change_past_results() -> None:
    w = world(n=4)
    cut = DAYS[300]
    full = run_backtest(momentum_spec(), w, ZERO_COST, cfg(DAYS[0], cut))
    trunc = run_backtest(momentum_spec(), w.until(cut), ZERO_COST, cfg(DAYS[0], cut))
    poisoned = Dataset(w.calendar_code,
                       [b if b.session <= cut else replace(b, close=b.close * 9, high=b.high * 9)
                        for b in w.bars], w.instruments, w.universe,
                       [s if s.observation_date <= cut else replace(s, value=-s.value)
                        for s in w.signals], w.actions, w.benchmark)  # fmt: skip
    pois = run_backtest(momentum_spec(), poisoned, ZERO_COST, cfg(DAYS[0], cut))
    assert full.equity == trunc.equity == pois.equity
    assert full.trades == trunc.trades == pois.trades


def test_late_known_signals_are_not_used_early() -> None:
    w = world(n=3)
    late = [
        replace(s, known_at=close_ts(s.observation_date) + timedelta(days=3)) for s in w.signals
    ]
    lw = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, late, (), w.benchmark)
    r = run_backtest(momentum_spec(every=1), lw, ZERO_COST, cfg(DAYS[0], DAYS[40]))
    assert r.pit["future_rejected"] > 0
    first_buy = min(o.session for o in r.orders)
    assert first_buy > DAYS[21].isoformat()  # lookback 20 + known 3 days late


def test_bankruptcy_delisting_without_price_goes_to_zero() -> None:
    closes = [100.0] * 30
    ins = replace(instrument(1), delisted_on=DAYS[20], delist_reason="BANKRUPTCY")
    r = run1(single_stock(closes, inst=ins), 30)
    t = [x for x in r.trades if x.exit_reason == "DELISTED"]
    assert len(t) == 1 and t[0].pnl == pytest.approx(-9950 * 100)
    assert r.flags["DELISTING_PRICE_ASSUMED_ZERO"] == 1
    assert r.equity[20] == pytest.approx(5000.0) and r.equity[-1] == pytest.approx(5000.0)


def test_merger_delisting_uses_final_price_and_stays_in_sample() -> None:
    ins = replace(
        instrument(1), delisted_on=DAYS[20], delist_reason="MERGER", delisting_price=120.0
    )
    r = run1(single_stock([100.0] * 30, inst=ins), 30, replace(ALWAYS, rebalance_every=5))
    exit_ = next(x for x in r.trades if x.exit_reason == "DELISTED")
    assert exit_.pnl == pytest.approx(exit_.shares * 20.0)
    assert not [o for o in r.orders if o.session > DAYS[20].isoformat() and o.side == "BUY"]
    assert r.survivorship["delisted_in_period"] == 1


def test_symbol_change_keeps_identity() -> None:
    ins = Instrument(1, (("ZZOLD", date(2000, 1, 1), DAYS[10]), ("ZZNEW", DAYS[10], None)),
                     date(2000, 1, 1))  # fmt: skip
    spec = replace(ALWAYS, rebalance_every=15)
    closes = [100.0] * 15 + [90.0] * 15
    data = single_stock(closes, inst=ins)
    r = run1(data, 30, spec)
    assert not [x for x in r.trades if x.exit_date == DAYS[10].isoformat()]  # no exit on rename
    assert all(x.symbol == "ZZNEW" for x in r.trades)
    assert r.survivorship["symbol_changes"] == 1


def _split_bars(split_at: int) -> list[Bar]:
    out = []
    for i, d in enumerate(DAYS[:20]):
        px = 100.0 if i < split_at else 50.0
        out.append(Bar(1, d, px, px, px, px, 1e6, source=SRC))
    return out


def test_split_with_raw_prices_has_no_equity_jump() -> None:
    sig = [SignalPoint(1, "always", 1.0, d, close_ts(d), None, "v1", SRC) for d in DAYS[:20]]
    base = single_stock([100.0] * 20)
    split = Dataset("NYSE", _split_bars(10), base.instruments, base.universe, sig,
                    [CorporateAction(1, DAYS[10], "SPLIT", 2.0, close_ts(DAYS[5]))])  # fmt: skip
    a, b = run1(base, 20), run1(split, 20)
    assert a.equity == pytest.approx(b.equity) and b.flags["SPLIT_APPLIED"] == 1


def test_dividend_is_credited() -> None:
    declared = close_ts(DAYS[5])  # declared before the ex-date (PIT known_at, P1-A)
    d = single_stock([100.0] * 20,
                     actions=[CorporateAction(1, DAYS[10], "DIVIDEND", 1.0, declared)])  # fmt: skip
    r = run1(d, 20)
    assert r.equity[-1] == pytest.approx(1_000_000 + 9950 * 1.0)
    assert r.flags["DIVIDEND_CREDITED"] == 1


def test_halt_skips_order_and_missing_bar_is_stale_mark() -> None:
    base = single_stock([100.0] * 10)
    bs = [replace(b, halted=True) if b.session == DAYS[1] else b for b in base.bars]
    halted = Dataset("NYSE", bs, base.instruments, base.universe, base.signals)
    r = run1(halted, 10, replace(ALWAYS, rebalance_every=5))
    assert r.flags["ORDER_SKIPPED_HALTED"] == 1
    gap = Dataset("NYSE", [b for b in base.bars if b.session != DAYS[4]], base.instruments,
                  base.universe, base.signals)  # fmt: skip
    r2 = run1(gap, 10)
    assert r2.flags["STALE_MARK"] == 1 and r2.equity[4] == pytest.approx(r2.equity[3])


def test_costs_reduce_returns_monotonically() -> None:
    w = world(n=4)
    tr = [run_backtest(momentum_spec(every=5), w, c, cfg()).metrics.total_return  # type: ignore[union-attr]
          for c in (ZERO_COST, CostModel(), COSTLY)]  # fmt: skip
    assert tr[0] > tr[1] > tr[2]  # type: ignore[operator]


def test_slippage_and_spread_applied_to_fill_price() -> None:
    r = run1(single_stock([100.0] * 5), 5, costs=CostModel(impact_coeff=0.0,
                                                          max_participation=None))  # fmt: skip
    assert r.orders[0].price == pytest.approx(100.0 * (1 + 10 / 1e4))
    assert r.orders[0].cost > 0


def test_liquidity_limit_partially_fills() -> None:
    r = run1(single_stock([100.0] * 5, volume=1000.0), 5, costs=CostModel())
    assert r.orders[0].filled == 100.0 and r.flags["LIQUIDITY_LIMITED_FILL"] >= 1
    r2 = run1(single_stock([100.0] * 5, volume=None), 5, costs=CostModel())
    assert r2.flags["VOLUME_UNKNOWN_NO_LIQUIDITY_CHECK"] >= 1


def test_fill_assumptions_compared_and_same_close_flagged() -> None:
    closes = [100.0, 100.0, 120.0, 120.0, 120.0]
    nxt = run1(single_stock(closes), 5)
    same = run1(single_stock(closes), 5, fill=Fill.SAME_CLOSE)
    assert any("UNREALISTIC_FILL" in w for w in same.warnings)
    assert not any("UNREALISTIC_FILL" in w for w in nxt.warnings)
    assert same.orders[0].session == DAYS[0].isoformat()


def test_extreme_and_invalid_prices() -> None:
    r = run1(single_stock([100.0] * 5 + [10_000.0] * 5), 10)
    assert r.metrics is not None and all(finite(x) for x in r.equity)
    base = single_stock([100.0] * 10)
    bad = [Bar(1, DAYS[5], 100.0, 100.0, -1.0, -1.0, 1e6) if b.session == DAYS[5] else b
           for b in base.bars]  # fmt: skip
    r2 = run1(Dataset("NYSE", bad, base.instruments, base.universe, base.signals), 10)
    assert r2.flags["INVALID_BAR:NON_POSITIVE_PRICE"] >= 1 and r2.flags["STALE_MARK"] == 1


def test_calendar_sessions_and_off_calendar_bars() -> None:
    assert date(2022, 7, 4) not in DAYS  # US holiday
    sat = Bar(1, date(2022, 1, 8), 100.0, 100.0, 100.0, 100.0, 1e6)
    r = run1(single_stock([100.0] * 10, extra_bars=[sat]), 10)
    assert r.flags["NON_SESSION_BAR_IGNORED"] == 1 and date(2022, 1, 8) not in r.sessions


def test_benchmark_relative_and_configurable() -> None:
    w = world(n=4)
    r = run_backtest(momentum_spec(), w, ZERO_COST, cfg())
    m = r.metrics
    assert m is not None and m.benchmark_total_return is not None
    assert m.relative_return == pytest.approx(m.total_return - m.benchmark_total_return)  # type: ignore[operator]
    renamed = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, w.signals, w.actions,
                      replace(w.benchmark, name="ZZ-OTHER-INDEX"))  # type: ignore[type-var]  # fmt: skip
    assert run_backtest(momentum_spec(), renamed, ZERO_COST, cfg()).equity == r.equity
    gappy = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, w.signals, w.actions,
                    replace(w.benchmark, points=w.benchmark.points[:-5]))  # type: ignore[union-attr,type-var]  # fmt: skip
    g = run_backtest(momentum_spec(), gappy, ZERO_COST, cfg())
    assert g.metrics.relative_return is None and g.flags["BENCHMARK_GAP"] == 1  # type: ignore[union-attr]
    nb = run_backtest(momentum_spec(), world(n=4, benchmark=False), ZERO_COST, cfg())
    assert nb.metrics.relative_return is None and nb.flags["NO_BENCHMARK"] == 1  # type: ignore[union-attr]


def _with_valuation(w: Dataset) -> Dataset:
    extra = [SignalPoint(s.instrument_id, "valuation.valuation_score", 60.0 + s.instrument_id,
                         s.observation_date, s.known_at, None, "valuation-v1",
                         "phase6-valuation:valuation-v1", Trust.UNVERIFIED)
             for s in w.signals if s.instrument_id in (1, 2)]  # fmt: skip
    return Dataset(w.calendar_code, w.bars, w.instruments, w.universe, list(w.signals) + extra,
                   w.actions, w.benchmark)  # fmt: skip


def test_phase6_valuation_signals_disabled_by_default() -> None:
    w = _with_valuation(world(n=3))
    spec = StrategySpec("ZZ-VAL", "1", (Rule("valuation.valuation_score", ">", 50.0),),
                        None, 2, 21)  # fmt: skip
    r = run_backtest(spec, w, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    assert not r.orders and r.pit["unverified_ignored"] > 0 and not r.unverified_inputs_used
    on = run_backtest(replace(spec, allow_unverified=True), w, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    assert on.orders and on.unverified_inputs_used
    assert any("UNVERIFIED_INPUTS" in x for x in on.warnings)


def test_metrics_with_incomplete_results() -> None:
    never = momentum_spec(threshold=10.0)  # no instrument can pass
    r = run_backtest(never, world(n=3), ZERO_COST, cfg(DAYS[0], DAYS[100]))
    m = r.metrics
    assert m is not None and m.trade_count == 0 and m.win_rate is None
    assert m.profit_factor is None and m.sharpe is None  # flat equity: zero volatility
    one = run_backtest(momentum_spec(), world(n=3), ZERO_COST, cfg(DAYS[5], DAYS[5]))
    assert one.status is Status.INSUFFICIENT_DATA


def test_combined_gate_is_subset_of_single_factor() -> None:
    w = world(n=6)
    extra = [replace(s, name="safety", value=float(s.instrument_id % 2)) for s in w.signals]
    w2 = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, list(w.signals) + extra,
                 (), w.benchmark)  # fmt: skip
    single = momentum_spec(top=6, threshold=0.0)
    combo = replace(
        single,
        strategy_id="ZZ-COMBO",
        rules=(Rule("momentum", ">", 0.0), Rule("safety", ">=", 1.0)),
    )
    a = run_backtest(single, w2, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    b = run_backtest(combo, w2, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    bought_a = {o.instrument_id for o in a.orders if o.side == "BUY"}
    bought_b = {o.instrument_id for o in b.orders if o.side == "BUY"}
    assert bought_b <= bought_a and all(i % 2 == 1 for i in bought_b)


def test_invalid_config() -> None:
    assert run1(single_stock([100.0] * 5), 5, initial_cash=-1.0).status is Status.INVALID_INPUT
    r = run_backtest(HOLD, single_stock([100.0] * 5), ZERO_COST, cfg(DAYS[5], DAYS[0]))
    assert r.status is Status.INVALID_INPUT


def test_different_windows_and_determinism() -> None:
    w = world(n=4)
    a = run_backtest(momentum_spec(), w, ZERO_COST, cfg(DAYS[0], DAYS[250]))
    b = run_backtest(momentum_spec(), w, ZERO_COST, cfg(DAYS[250], DAYS[-1]))
    assert len(a.sessions) == 251 and len(b.sessions) == len(DAYS) - 250
    assert run_backtest(momentum_spec(), w, CostModel(), cfg()) == run_backtest(
        momentum_spec(), w, CostModel(), cfg())  # fmt: skip
    _ = bars  # fixtures used elsewhere


def test_point_in_time_membership_prevents_selection_before_joining() -> None:
    from pqp.backtest.data import Membership, Universe

    w = world(n=3)
    late = Universe("ZZ-PIT", (Membership(1, date(2000, 1, 1)), Membership(2, date(2000, 1, 1)),
                               Membership(3, DAYS[100])), True, SRC)  # fmt: skip
    lw = Dataset(w.calendar_code, w.bars, w.instruments, late, w.signals, (), w.benchmark)
    r = run_backtest(momentum_spec(top=3), lw, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    assert all(o.session > DAYS[100].isoformat() for o in r.orders if o.instrument_id == 3)
    assert any(o.instrument_id == 3 for o in r.orders)
