"""Phase 7 first-review P1 remediation (SYNTHETIC TEST DATA only; nothing is executed).

P1-A corporate-action PIT, P1-B benchmark PIT, P1-C pending orders across splits, P1-D
walk-forward configuration validation, T-17 re-entry sizing at today's close.
"""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from pqp.backtest import robustness as rob_mod
from pqp.backtest import validation as val_mod
from pqp.backtest.data import (
    BENCHMARK_GRACE,
    Bar,
    Benchmark,
    BenchmarkPoint,
    CorporateAction,
    Dataset,
    Membership,
    SignalPoint,
    Universe,
    benchmark_levels,
    select_actions,
)
from pqp.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from pqp.backtest.record import build_record
from pqp.backtest.robustness import parameter_sensitivity, regime_breakdown, time_halves
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import Trust
from pqp.backtest.validation import OBJECTIVES, WalkForwardConfig, walk_forward
from tests.unit.phase7.fixtures import (
    ALWAYS,
    CAL,
    SRC,
    ZERO_COST,
    cfg,
    close_ts,
    instrument,
    momentum_spec,
    sessions,
    world,
)

DAYS = sessions()
HOLD = replace(ALWAYS, rebalance_every=100_000)  # decide on the first session, then hold
RUN_AS_OF = datetime(2026, 11, 27, tzinfo=UTC)


def open_ts(d: date) -> datetime:
    s = CAL.session(d)
    assert s is not None
    return s.regular_open


def flat_bars(inst: int, prices: list[float], days: list[date] | None = None) -> list[Bar]:
    days = days or DAYS[: len(prices)]
    return [Bar(inst, d, p, p, p, p, 1e6, source=SRC) for d, p in zip(days, prices, strict=True)]


def dataset(prices: dict[int, list[float]], actions: list[CorporateAction] = (),  # type: ignore[assignment]
            signals: list[SignalPoint] | None = None,
            benchmark: Benchmark | None = None) -> Dataset:  # fmt: skip
    n = len(next(iter(prices.values())))
    bars = [b for inst, ps in prices.items() for b in flat_bars(inst, ps)]
    sig = signals if signals is not None else [
        SignalPoint(inst, "always", 1.0, d, close_ts(d), None, "v1", SRC)
        for inst in prices for d in DAYS[:n]]  # fmt: skip
    insts = [instrument(i) for i in prices]
    uni = Universe("ZZ", tuple(Membership(i, date(2000, 1, 1)) for i in prices), True, SRC)
    return Dataset("NYSE", bars, insts, uni, sig, list(actions), benchmark)


def run(data: Dataset, n: int, spec: StrategySpec = HOLD, **kw: Any) -> BacktestResult:
    return run_backtest(spec, data, ZERO_COST, cfg(DAYS[0], DAYS[n - 1], **kw))


def split_prices(n: int, at: int, ratio: float, before: float = 100.0) -> list[float]:
    return [before if i < at else before / ratio for i in range(n)]


# ---------------------------------------------------------------- P1-A corporate-action PIT --


def test_p1a_split_known_before_ex_date_is_applied() -> None:
    a = CorporateAction(1, DAYS[10], "SPLIT", 2.0, close_ts(DAYS[5]))
    r = run(dataset({1: split_prices(20, 10, 2.0)}, [a]), 20)
    assert r.flags["SPLIT_APPLIED"] == 1 and r.pit["actions_used_known"] == 1
    assert r.equity == pytest.approx([1_000_000.0] * 20)  # raw price halves, shares double
    assert not any("CORPORATE_ACTION_NOT_APPLIED" in w for w in r.warnings)


def test_p1a_known_at_exactly_at_the_open_is_known_one_second_later_is_not() -> None:
    at_open = CorporateAction(1, DAYS[10], "DIVIDEND", 1.0, open_ts(DAYS[10]))
    late = replace(at_open, known_at=open_ts(DAYS[10]) + timedelta(seconds=1))
    assert run(dataset({1: [100.0] * 20}, [at_open]), 20).flags["DIVIDEND_CREDITED"] == 1
    r = run(dataset({1: [100.0] * 20}, [late]), 20)
    assert "DIVIDEND_CREDITED" not in r.flags and r.pit["actions_refused_known_after_open"] == 1


def test_p1a_dividend_known_before_ex_date_is_credited() -> None:
    a = CorporateAction(1, DAYS[10], "DIVIDEND", 2.0, close_ts(DAYS[3]))
    r = run(dataset({1: [100.0] * 20}, [a]), 20)
    assert r.equity[-1] == pytest.approx(1_000_000 + 9950 * 2.0)
    assert r.flags["DIVIDEND_CREDITED"] == 1 and r.pit["actions_used_known"] == 1


@pytest.mark.parametrize("kind", ["SPLIT", "DIVIDEND"])
def test_p1a_action_known_after_the_ex_date_is_not_used(kind: str) -> None:
    a = CorporateAction(1, DAYS[10], kind, 2.0, close_ts(DAYS[12]))  # public only later
    prices = split_prices(20, 10, 2.0) if kind == "SPLIT" else [100.0] * 20
    r = run(dataset({1: prices}, [a]), 20)
    assert "SPLIT_APPLIED" not in r.flags and "DIVIDEND_CREDITED" not in r.flags
    assert r.pit["actions_refused_known_after_open"] == 1 and r.pit["actions_used_known"] == 0
    assert any(w.startswith("CORPORATE_ACTION_NOT_APPLIED: 1") for w in r.warnings)
    if kind == "DIVIDEND":
        assert r.equity[-1] == pytest.approx(1_000_000.0)  # no dividend from the future


def test_p1a_missing_known_at_refused_by_default_and_flagged_when_allowed() -> None:
    a = CorporateAction(1, DAYS[10], "DIVIDEND", 1.0)  # known_at missing: PIT INCOMPLETE
    data = dataset({1: [100.0] * 20}, [a])
    strict = run(data, 20)
    assert "DIVIDEND_CREDITED" not in strict.flags
    assert strict.pit["actions_refused_known_at_missing"] == 1
    assert any("CORPORATE_ACTION_NOT_APPLIED" in w for w in strict.warnings)
    lax = run(data, 20, allow_incomplete_actions=True)
    assert lax.flags["DIVIDEND_CREDITED"] == 1 and lax.pit["actions_used_pit_incomplete"] == 1
    assert any(w.startswith("PIT_INCOMPLETE_ACTIONS: 1") for w in lax.warnings)
    rec = build_record(lax, HOLD, ZERO_COST, cfg(DAYS[0], DAYS[19],
                       allow_incomplete_actions=True), RUN_AS_OF)  # fmt: skip
    assert rec["execution"]["allow_incomplete_actions"] is True  # type: ignore[index]
    pit = rec["sections"]["4_data_completeness"]["pit"]  # type: ignore[index]
    assert pit["actions_used_pit_incomplete"] == 1


def test_p1a_naive_known_at_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        CorporateAction(1, DAYS[10], "SPLIT", 2.0, datetime(2022, 1, 5, 12))  # noqa: DTZ001


def test_p1a_changing_a_future_known_action_cannot_change_the_past() -> None:
    base = [CorporateAction(1, DAYS[10], "DIVIDEND", 1.0, close_ts(DAYS[3]))]
    future_fix = CorporateAction(1, DAYS[10], "DIVIDEND", 9.0, close_ts(DAYS[40]))  # correction
    future_new = CorporateAction(1, DAYS[15], "SPLIT", 2.0, close_ts(DAYS[30]))  # known later
    ref = run(dataset({1: [100.0] * 20}, base), 20)
    for extra in ([future_fix], [future_new], [future_fix, replace(future_new, value=5.0)]):
        r = run(dataset({1: [100.0] * 20}, base + extra), 20)
        assert r.equity == ref.equity and r.trades == ref.trades and r.orders == ref.orders
        assert r.flags.get("DIVIDEND_CREDITED") == 1 and "SPLIT_APPLIED" not in r.flags


def test_p1a_latest_version_known_by_the_open_wins_and_is_applied_once() -> None:
    v1 = CorporateAction(1, DAYS[10], "DIVIDEND", 1.0, close_ts(DAYS[3]))
    v2 = CorporateAction(1, DAYS[10], "DIVIDEND", 1.5, close_ts(DAYS[6]))  # correction, in time
    r = run(dataset({1: [100.0] * 20}, [v2, v1]), 20)
    assert r.flags["DIVIDEND_CREDITED"] == 1 and r.pit["actions_superseded_versions"] == 1
    assert r.equity[-1] == pytest.approx(1_000_000 + 9950 * 1.5)
    sel = select_actions([v1, v2], open_ts(DAYS[10]))
    assert [x[0].value for x in sel.applied] == [1.5]
    assert [x[0].value for x in select_actions([v1, v2], close_ts(DAYS[4])).applied] == [1.0]


def test_p1a_until_applies_the_same_boundary_to_actions() -> None:
    end = DAYS[20]
    known = CorporateAction(1, DAYS[10], "DIVIDEND", 1.0, close_ts(DAYS[5]))
    at_close = CorporateAction(2, DAYS[11], "DIVIDEND", 1.0, close_ts(end))
    known_later = CorporateAction(1, DAYS[12], "SPLIT", 2.0, close_ts(end) + timedelta(seconds=1))
    undated = CorporateAction(1, DAYS[13], "DIVIDEND", 1.0)
    after_end = CorporateAction(1, DAYS[25], "DIVIDEND", 1.0, close_ts(DAYS[5]))
    w = dataset({1: [100.0] * 30, 2: [100.0] * 30},
                [known, at_close, known_later, undated, after_end])  # fmt: skip
    kept = set(w.until(end).actions)
    assert kept == {known, at_close, undated}  # undated stays, marked: refused by the engine
    # a walk-forward style run on the cut view equals the full run over the same window
    full = run_backtest(HOLD, w, ZERO_COST, cfg(DAYS[0], end))
    assert run_backtest(HOLD, w.until(end), ZERO_COST, cfg(DAYS[0], end)).equity == full.equity


def test_p1a_off_session_ex_date_is_flagged_not_silently_dropped() -> None:
    sat = CorporateAction(1, date(2022, 1, 8), "DIVIDEND", 1.0, close_ts(DAYS[0]))
    r = run(dataset({1: [100.0] * 20}, [sat]), 20)
    assert r.flags["CORPORATE_ACTION_OFF_SESSION_IGNORED"] == 1


# ---------------------------------------------------------------------- P1-B benchmark PIT --


def bench(n: int, known: Any = "close", level: float = 100.0, name: str = "ZZ-IDX") -> Benchmark:
    def ts(d: date) -> datetime | None:
        if known == "close":
            return close_ts(d) + timedelta(hours=1)
        out: datetime | None = known(d) if callable(known) else known
        return out

    return Benchmark(name, SRC, tuple(BenchmarkPoint(d, level * (1.001**i), ts(d))
                                      for i, d in enumerate(DAYS[:n])))  # fmt: skip


def with_bench(b: Benchmark | None, n: int = 120) -> Dataset:
    return dataset({1: [100.0 * (1.0005**i) for i in range(n)]}, benchmark=b)


def test_p1b_valid_known_at_is_used() -> None:
    r = run(with_bench(bench(120)), 120)
    assert r.benchmark_status == "PIT_COMPLETE" and r.benchmark_levels is not None
    assert r.metrics is not None and r.metrics.relative_return is not None
    assert regime_breakdown(r) is not None


def test_p1b_grace_boundary_and_known_late_point() -> None:
    edge = bench(120, known=lambda d: close_ts(d) + BENCHMARK_GRACE)
    assert run(with_bench(edge), 120).benchmark_status == "PIT_COMPLETE"
    pts = list(bench(120).points)
    pts[50] = replace(pts[50], known_at=close_ts(DAYS[50]) + BENCHMARK_GRACE
                      + timedelta(seconds=1))  # fmt: skip
    r = run(with_bench(replace(bench(120), points=tuple(pts))), 120)
    assert r.benchmark_levels is None and r.benchmark_status == "UNAVAILABLE:KNOWN_LATE"
    assert r.metrics is not None and r.metrics.relative_return is None
    assert r.metrics.benchmark_total_return is None and regime_breakdown(r) is None
    assert r.flags["BENCHMARK_KNOWN_LATE"] == 1
    assert any(w.startswith("BENCHMARK_UNAVAILABLE:KNOWN_LATE") for w in r.warnings)


def test_p1b_missing_known_at_unavailable_by_default_flagged_when_allowed() -> None:
    pts = list(bench(120).points)
    pts[30] = replace(pts[30], known_at=None)
    data = with_bench(replace(bench(120), points=tuple(pts)))
    strict = run(data, 120)
    assert strict.benchmark_levels is None
    assert strict.benchmark_status == "UNAVAILABLE:KNOWN_AT_MISSING"
    assert strict.metrics is not None and strict.metrics.relative_return is None
    assert regime_breakdown(strict) is None
    lax = run(data, 120, allow_incomplete_benchmark=True)
    assert lax.benchmark_status == "PIT_INCOMPLETE" and lax.benchmark_levels is not None
    assert lax.flags["BENCHMARK_KNOWN_AT_MISSING"] == 1
    assert any(w.startswith("PIT_INCOMPLETE_BENCHMARK") for w in lax.warnings)
    rec = build_record(strict, HOLD, ZERO_COST, cfg(DAYS[0], DAYS[119]), RUN_AS_OF)
    assert rec["benchmark"] == {"status": "UNAVAILABLE:KNOWN_AT_MISSING", "used": False}


def test_p1b_naive_known_at_and_non_positive_level_rejected() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        BenchmarkPoint(DAYS[0], 100.0, datetime(2022, 1, 3, 22))  # noqa: DTZ001
    for bad in (0.0, -1.0):
        with pytest.raises(ValueError, match="> 0"):
            BenchmarkPoint(DAYS[0], bad, close_ts(DAYS[0]))


def test_p1b_future_revision_of_benchmark_history_cannot_change_past_results() -> None:
    b = bench(120)
    ref = run(with_bench(b), 120)
    revised = tuple(BenchmarkPoint(p.session, p.level * 3, close_ts(DAYS[119]) + timedelta(days=30))
                    for p in b.points)  # fmt: skip
    r = run(with_bench(replace(b, points=b.points + revised)), 120)
    assert r.benchmark_levels == ref.benchmark_levels and r.metrics == ref.metrics
    assert r.flags["BENCHMARK_REVISION_KNOWN_LATER_IGNORED"] == 120
    assert regime_breakdown(r) == regime_breakdown(ref)
    # a revision public within the grace window is the latest version known: it is used
    quick = tuple(BenchmarkPoint(p.session, p.level * 2, close_ts(p.session) + timedelta(hours=2))
                  for p in b.points)  # fmt: skip
    q = run(with_bench(replace(b, points=b.points + quick)), 120)
    assert q.benchmark_levels == tuple(x * 2 for x in ref.benchmark_levels)  # type: ignore[union-attr]


def test_p1b_missing_benchmark_and_gap_give_none_with_explicit_status() -> None:
    none = run(with_bench(None), 120)
    assert none.benchmark_status == "NOT_SUPPLIED" and none.flags["NO_BENCHMARK"] == 1
    assert none.metrics is not None and none.metrics.relative_return is None
    gap = run(with_bench(replace(bench(120), points=bench(120).points[:-1])), 120)
    assert gap.benchmark_status == "UNAVAILABLE:GAP" and gap.flags["BENCHMARK_GAP"] == 1
    assert regime_breakdown(gap) is None


def test_p1b_until_drops_benchmark_points_known_after_the_cut() -> None:
    end = DAYS[60]
    b = bench(120)
    late_rev = BenchmarkPoint(DAYS[10], 1.0, close_ts(end) + BENCHMARK_GRACE + timedelta(seconds=1))
    edge_rev = BenchmarkPoint(DAYS[11], 2.0, close_ts(end) + BENCHMARK_GRACE)
    cut = with_bench(replace(b, points=(*b.points, late_rev, edge_rev))).until(end)
    assert cut.benchmark is not None
    assert late_rev not in cut.benchmark.points and edge_rev in cut.benchmark.points
    assert max(p.session for p in cut.benchmark.points) == end


def test_p1b_one_rule_for_every_benchmark_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    """time_halves keeps the run's PIT policies (it used to rebuild the config and drop them)."""
    seen: list[BacktestConfig] = []
    orig = run_backtest

    def spy(spec, data, costs, c):  # type: ignore[no-untyped-def]
        seen.append(c)
        return orig(spec, data, costs, c)

    monkeypatch.setattr(rob_mod, "run_backtest", spy)
    c = cfg(DAYS[0], DAYS[119], allow_incomplete_benchmark=True, allow_incomplete_actions=True,
            trials=3)  # fmt: skip
    time_halves(momentum_spec(), world(n=2), ZERO_COST, DAYS[:120], c)
    assert len(seen) == 2 and all(x.allow_incomplete_benchmark and x.allow_incomplete_actions
                                  and x.trials == 3 for x in seen)  # fmt: skip
    series = benchmark_levels(bench(5), [(d, close_ts(d)) for d in DAYS[:5]])
    assert series.status == "PIT_COMPLETE" and series.levels is not None


# ------------------------------------------------------------ P1-C pending orders and splits --


def test_p1c_pending_buy_is_adjusted_by_a_2_for_1_split() -> None:
    # decided at the close of DAYS[0] (price 100) -> filled at the open of DAYS[1] (split 2:1)
    a = CorporateAction(1, DAYS[1], "SPLIT", 2.0, close_ts(DAYS[0]) - timedelta(days=7))
    r = run(dataset({1: split_prices(10, 1, 2.0)}, [a]), 10)
    buy = r.orders[0]
    assert buy.side == "BUY" and buy.requested == 19_900 and buy.filled == 19_900
    assert buy.price == 50.0 and buy.note == "SPLIT_ADJUSTED x2"
    assert buy.filled * buy.price == pytest.approx(9_950 * 100.0)  # same notional exposure
    assert r.flags["SPLIT_PENDING_ORDER_ADJUSTED"] == 1 and "SPLIT_APPLIED" not in r.flags
    assert r.exposures[1] == pytest.approx(0.995) and r.equity[-1] == pytest.approx(1_000_000.0)


def test_p1c_pending_sell_is_adjusted_by_a_2_for_1_split() -> None:
    n = 12
    sig = [SignalPoint(1, "always", 1.0 if i < 5 else 0.0, d, close_ts(d), None, "v1", SRC)
           for i, d in enumerate(DAYS[:n])]  # fmt: skip
    a = CorporateAction(1, DAYS[6], "SPLIT", 2.0, close_ts(DAYS[2]))
    spec = replace(ALWAYS, rebalance_every=5)  # decides at DAYS[0] (buy) and DAYS[5] (exit)
    r = run(dataset({1: split_prices(n, 6, 2.0)}, [a], sig), n, spec)
    sell = next(o for o in r.orders if o.side == "SELL")
    assert sell.session == DAYS[6].isoformat() and sell.requested == 19_900
    assert sell.filled == 19_900 and sell.note == "SPLIT_ADJUSTED x2"
    assert r.flags["SPLIT_APPLIED"] == 1 and r.flags["SPLIT_PENDING_ORDER_ADJUSTED"] == 1
    assert r.exposures[6] == 0.0 and r.equity[-1] == pytest.approx(1_000_000.0)
    t = r.trades[-1]
    assert t.shares == 19_900 and t.pnl == pytest.approx(0.0)


def test_p1c_whole_share_rounding_is_recorded_not_hidden() -> None:
    a = CorporateAction(1, DAYS[1], "SPLIT", 4 / 3, close_ts(DAYS[0]))  # 9950 * 4/3 = 13266.67
    r = run(dataset({1: split_prices(10, 1, 4 / 3)}, [a]), 10)
    buy = r.orders[0]
    assert buy.requested == 13_266 and buy.filled == 13_266
    assert buy.note.startswith("SPLIT_ADJUSTED x1.33333")
    assert "0.666667 share fraction not ordered (whole shares)" in buy.note
    assert r.flags["SPLIT_ORDER_FRACTION_NOT_ORDERED"] == 1


def test_p1c_consecutive_splits_each_applied_once() -> None:
    a1 = CorporateAction(1, DAYS[1], "SPLIT", 2.0, close_ts(DAYS[0]))  # hits the pending buy
    a2 = CorporateAction(1, DAYS[2], "SPLIT", 3.0, close_ts(DAYS[0]))  # hits the position
    prices = [100.0, 50.0] + [50.0 / 3] * 8
    r = run(dataset({1: prices}, [a1, a2]), 10)
    assert [o.requested for o in r.orders] == [19_900]  # adjusted once, not again by a2
    assert r.flags["SPLIT_PENDING_ORDER_ADJUSTED"] == 1 and r.flags["SPLIT_APPLIED"] == 1
    assert r.equity == pytest.approx([1_000_000.0] * 10)
    assert r.exposures[-1] == pytest.approx(0.995)


def test_p1c_several_instruments_split_separately() -> None:
    known = close_ts(DAYS[0]) - timedelta(days=3)
    acts = [CorporateAction(1, DAYS[1], "SPLIT", 2.0, known),
            CorporateAction(2, DAYS[1], "SPLIT", 4.0, known)]  # fmt: skip
    data = dataset({1: split_prices(10, 1, 2.0), 2: split_prices(10, 1, 4.0),
                    3: [100.0] * 10}, acts)  # fmt: skip
    spec = replace(HOLD, max_positions=3)
    r = run(data, 10, spec)
    by = {o.instrument_id: o for o in r.orders}
    per_name = 1_000_000 * 0.995 / 3
    assert by[1].filled == 2 * int(per_name // 100) and by[1].price == 50.0
    assert by[2].filled == 4 * int(per_name // 100) and by[2].price == 25.0
    assert by[3].filled == int(per_name // 100) and by[3].note == ""
    assert r.flags["SPLIT_PENDING_ORDER_ADJUSTED"] == 2
    spent = 0.0
    for o in by.values():
        assert o.price is not None
        assert o.filled * o.price == pytest.approx(int(per_name // 100) * 100.0)
        spent += o.filled * o.price
    # zero costs and flat post-split prices: cash = 1e6 - spent, holdings = spent
    assert r.equity == pytest.approx([1_000_000.0] * 10)
    assert r.exposures[-1] == pytest.approx(spent / 1_000_000.0)


def test_p1c_unknown_split_does_not_touch_pending_orders() -> None:
    a = CorporateAction(1, DAYS[1], "SPLIT", 2.0, close_ts(DAYS[3]))  # public only later
    r = run(dataset({1: split_prices(10, 1, 2.0)}, [a]), 10)
    assert r.orders[0].requested == 9_950 and r.orders[0].note == ""
    assert "SPLIT_PENDING_ORDER_ADJUSTED" not in r.flags
    assert any(w.startswith("CORPORATE_ACTION_NOT_APPLIED: 1") for w in r.warnings)


# --------------------------------------------------- T-17 re-entry sized at today's close --


def test_t17_reentry_is_sized_at_todays_close_not_a_stale_one() -> None:
    n = 30
    sig = []
    for i, d in enumerate(DAYS[:n]):
        best = 1 if (i < 5 or i >= 15) else 2
        sig += [SignalPoint(k, "s", 1.0 if k == best else 0.0, d, close_ts(d), None, "v1", SRC)
                for k in (1, 2)]  # fmt: skip
    data = dataset({1: [100.0 if i < 10 else 50.0 for i in range(n)], 2: [100.0] * n},
                   signals=sig)  # fmt: skip
    spec = StrategySpec("ZZ-T17", "1", (Rule("s", ">=", 1.0),), None, 1, 5)
    r = run(data, n, spec)
    reentry = [o for o in r.orders if o.instrument_id == 1 and o.side == "BUY"][1]
    assert reentry.price == 50.0 and reentry.filled == 19_900  # not 9_950 (stale price 100)


# ---------------------------------------------------- P1-D walk-forward config validation --


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"train_sessions": 0}, "train_sessions"),
        ({"train_sessions": -5}, "train_sessions"),
        ({"test_sessions": 0}, "test_sessions"),
        ({"step_sessions": 0}, "step_sessions"),
        ({"step_sessions": -1}, "step_sessions"),
        ({"holdout_sessions": -1}, "holdout_sessions"),
        ({"min_holdout_sessions": -1}, "min_holdout_sessions"),
        ({"objective": "no_such_metric"}, "unsupported objective"),
        ({"objective": "flags"}, "unsupported objective"),
        ({"objective": "trade_count"}, "unsupported objective"),
        ({"train_sessions": True}, "train_sessions"),
        ({"test_sessions": 2.5}, "test_sessions"),
        ({"fill": "NEXT_OPEN"}, "fill"),
    ],
)
def test_p1d_invalid_config_rejected_at_construction(kw: dict[str, Any], match: str) -> None:
    base: dict[str, Any] = {"train_sessions": 50, "test_sessions": 20}
    with pytest.raises(ValueError, match=match):
        WalkForwardConfig(**(base | kw))


def _spy_runs(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []

    def boom(*a: object, **k: object) -> None:
        calls.append(a)
        raise AssertionError("no back-test may run for an invalid configuration")

    monkeypatch.setattr(val_mod, "run_backtest", boom)
    return calls


def test_p1d_start_after_end_rejected_before_any_run(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _spy_runs(monkeypatch)
    ok = WalkForwardConfig(train_sessions=50, test_sessions=20)
    with pytest.raises(ValueError, match="after end"):
        walk_forward(lambda p: momentum_spec(), [{}], world(n=2), ZERO_COST, DAYS[100], DAYS[0], ok)
    assert calls == []


MUTABLE = ["step_sessions", "train_sessions", "test_sessions", "holdout_sessions",
           "min_holdout_sessions", "objective"]  # fmt: skip


@pytest.mark.parametrize("field", MUTABLE)
def test_p1d_config_mutated_after_construction_is_rechecked(
    field: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _spy_runs(monkeypatch)
    c = WalkForwardConfig(train_sessions=50, test_sessions=20)
    object.__setattr__(c, field, "nope" if field == "objective" else (0 if field in (
        "step_sessions", "train_sessions", "test_sessions") else -1))  # fmt: skip
    with pytest.raises(ValueError):
        walk_forward(lambda p: momentum_spec(), [{}], world(n=2), ZERO_COST, DAYS[0], DAYS[-1], c)
    assert calls == []


def test_p1d_default_step_only_when_none() -> None:
    c = WalkForwardConfig(train_sessions=200, test_sessions=100, holdout_sessions=153)
    assert c.step == 100 and replace(c, step_sessions=30).step == 30
    w = world(n=3)

    def build(p):  # type: ignore[no-untyped-def]
        return momentum_spec(top=int(p["top"]), every=10)

    grid = [{"top": 1}, {"top": 2}]
    dflt = walk_forward(build, grid, w, ZERO_COST, DAYS[0], DAYS[-1], c)
    expl = walk_forward(build, grid, w, ZERO_COST, DAYS[0], DAYS[-1], replace(c, step_sessions=100))
    assert len(dflt.windows) == 4 and dflt.windows == expl.windows
    assert [x.test[0] for x in dflt.windows] == [DAYS[200 + 100 * k] for k in range(4)]


def test_p1d_every_supported_objective_is_a_float_metric_and_sensitivity_checks_it() -> None:
    assert {"sharpe", "total_return", "cagr", "calmar", "relative_return"} <= OBJECTIVES
    assert not {"flags", "trials", "observations", "trade_count"} & OBJECTIVES
    with pytest.raises(ValueError, match="unsupported objective"):
        parameter_sensitivity(lambda p: momentum_spec(), [{}], world(n=2), ZERO_COST,
                              cfg(DAYS[0], DAYS[50]), objective="nope")  # fmt: skip


# ------------------------- T-18 / T-19 Phase 6 gate (found in the Phase 5/6/7 integration) --


@pytest.mark.parametrize("source", ["relabelled", "phase6-valuation:valuation-v1"])
def test_t18_valuation_namespace_cannot_be_verified_whatever_the_source(source: str) -> None:
    with pytest.raises(ValueError, match="Phase 6"):
        SignalPoint(1, "valuation.valuation_score", 80.0, DAYS[0], close_ts(DAYS[0]), None, "v1",
                    source)  # fmt: skip
    ok = SignalPoint(1, "valuation.valuation_score", 80.0, DAYS[0], close_ts(DAYS[0]), None,
                     "v1", source, Trust.UNVERIFIED)  # fmt: skip
    assert ok.trust is Trust.UNVERIFIED


@pytest.mark.parametrize("trust", ["VERIFIED", "UNVERIFIED"])
def test_t18_trust_given_as_a_string_is_coerced_not_trusted(trust: str) -> None:
    p = SignalPoint(1, "s", 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", SRC, trust)  # type: ignore[arg-type]
    assert p.trust is Trust(trust)
    d = dataset({1: [100.0] * 5}, signals=[p])
    q = d.query(1, ["s"], close_ts(DAYS[2]))
    assert ("s" in q.values) is (trust == "VERIFIED")
    with pytest.raises(ValueError):
        SignalPoint(1, "s", 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", SRC, "verified")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Phase 6"):
        SignalPoint(1, "valuation.x", 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", SRC,
                    "VERIFIED")  # type: ignore[arg-type]  # fmt: skip


def test_t18_gate_flags_must_be_real_bools() -> None:
    for k in ("allow_unverified", "allow_incomplete_pit"):
        with pytest.raises(ValueError, match="bool"):
            kw: dict[str, Any] = {k: "false"}
            replace(ALWAYS, **kw)
    bad = run(dataset({1: [100.0] * 5}), 5, allow_incomplete_actions="no")
    assert bad.status.value == "INVALID_INPUT" and bad.warnings == (
        "PIT policy flags must be bool",
    )


def test_t19_record_states_the_phase6_gate_explicitly() -> None:
    r = run(dataset({1: [100.0] * 5}), 5)
    rec = build_record(r, HOLD, ZERO_COST, cfg(DAYS[0], DAYS[4]), RUN_AS_OF)
    gate = rec["sections"]["4_data_completeness"]["unverified_inputs"]  # type: ignore[index]
    assert gate == {"allowed_by_strategy": False, "used": False, "reads_ignored": 0,
                    "phase6_valuation_default": "DISABLED",
                    "phase6_valuation_review_status": "PENDING_SECOND_INDEPENDENT_REVIEW",
                    "phase6_valuation_trust": "UNVERIFIED"}  # fmt: skip
