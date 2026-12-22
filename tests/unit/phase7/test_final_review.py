"""Phase 7 final-review remediation R7-01 .. R7-08 (2026-12-03, SYNTHETIC TEST DATA)."""

from dataclasses import replace
from datetime import date
from typing import Any

import pytest

from pqp.backtest.costs import ZERO_COST, CostModel, simulate_fill
from pqp.backtest.data import (
    Bar,
    Benchmark,
    BenchmarkPoint,
    CorporateAction,
    Dataset,
    Membership,
    SignalPoint,
    Universe,
    benchmark_levels,
)
from pqp.backtest.engine import run_backtest
from pqp.backtest.record import build_record
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import Status, Trust
from pqp.backtest.validation import WalkForwardConfig, walk_forward
from tests.unit.phase7.fixtures import (
    ALWAYS,
    SRC,
    cfg,
    close_ts,
    instrument,
    momentum_spec,
    sessions,
    single_stock,
    world,
)

DAYS = sessions()
EVERY = replace(ALWAYS, rebalance_every=1)


def one(bars_upto: int, signal_from: int, **inst_kw: Any) -> Dataset:
    bars = [Bar(1, d, 100.0, 100.0, 100.0, 100.0, 1e6, source=SRC) for d in DAYS[: bars_upto + 1]]
    sig = [SignalPoint(1, "always", 1.0, d, close_ts(d), None, "v1", SRC)
           for d in DAYS[signal_from : bars_upto + 1]]  # fmt: skip
    uni = Universe("U", (Membership(1, date(2000, 1, 1)),), True, SRC)
    return Dataset("NYSE", bars, [replace(instrument(1), **inst_kw)], uni, sig)


def test_r7_01_order_for_a_name_delisting_today_is_cancelled() -> None:
    data = one(3, 2, delisted_on=DAYS[3], delist_reason="MERGER", delisting_price=100.0)
    r = run_backtest(EVERY, data, ZERO_COST, cfg(DAYS[0], DAYS[9]))
    assert not [o for o in r.orders if o.filled > 0]
    assert r.flags["ORDER_CANCELLED_NOT_LISTED"] == 1
    assert any(o.note == "CANCELLED_NOT_LISTED" for o in r.orders)
    assert max(r.exposures) == 0.0 and not any("OPEN_POSITIONS" in w for w in r.warnings)


def test_r7_02_delisting_date_on_a_weekend_still_closes_the_position() -> None:
    sat = date(2022, 1, 8)
    assert sat.weekday() == 5
    data = one(4, 0, delisted_on=sat, delist_reason="BANKRUPTCY")
    r = run_backtest(replace(ALWAYS, rebalance_every=100), data, ZERO_COST, cfg(DAYS[0], DAYS[9]))
    t = [x for x in r.trades if x.exit_reason == "DELISTED"]
    assert len(t) == 1 and t[0].exit_date == date(2022, 1, 10).isoformat()
    assert r.flags["DELISTED_ON_NON_SESSION_DATE"] == 1
    assert r.equity[-1] == pytest.approx(1_000_000 - 9950 * 100.0)


@pytest.mark.parametrize("fill", ["NEXT_OPEN", "NEXT_CLOSE", "SAME_CLOSE"])
def test_r7_03_fill_given_as_a_string_behaves_like_the_enum(fill: str) -> None:
    from pqp.backtest.types import Fill

    data = single_stock([100.0, 110.0, 120.0, 130.0, 140.0])
    a = run_backtest(ALWAYS, data, ZERO_COST, cfg(DAYS[0], DAYS[4], fill=Fill(fill)))
    b = run_backtest(ALWAYS, data, ZERO_COST, cfg(DAYS[0], DAYS[4], fill=fill))
    assert a.orders == b.orders and a.equity == b.equity and a.warnings == b.warnings
    build_record(b, ALWAYS, ZERO_COST, cfg(DAYS[0], DAYS[4], fill=fill), close_ts(DAYS[4]))
    bad = run_backtest(ALWAYS, data, ZERO_COST, cfg(DAYS[0], DAYS[4], fill="BOGUS"))
    assert bad.status is Status.INVALID_INPUT


def test_r7_04_equal_known_at_conflicts_are_ambiguous_and_order_independent() -> None:
    k = close_ts(DAYS[0])
    a1 = CorporateAction(1, DAYS[3], "SPLIT", 2.0, k)
    a2 = CorporateAction(1, DAYS[3], "SPLIT", 3.0, k)
    base = single_stock([100.0] * 8)
    runs = []
    for acts in ([a1, a2], [a2, a1]):
        d = Dataset("NYSE", base.bars, base.instruments, base.universe, base.signals, acts)
        runs.append(run_backtest(replace(ALWAYS, rebalance_every=100), d, ZERO_COST,
                                 cfg(DAYS[0], DAYS[7])))  # fmt: skip
    assert runs[0].equity == runs[1].equity and "SPLIT_APPLIED" not in runs[0].flags
    # RR-07: counted as ambiguous, not as "known_at missing" (both versions have a known_at)
    assert runs[0].pit["actions_refused_ambiguous"] == 1
    assert runs[0].pit["actions_refused_known_at_missing"] == 0
    pts = (BenchmarkPoint(DAYS[0], 100.0, close_ts(DAYS[0])),
           BenchmarkPoint(DAYS[0], 101.0, close_ts(DAYS[0])))  # fmt: skip
    for order in (pts, pts[::-1]):
        s = benchmark_levels(Benchmark("B", SRC, order), [(DAYS[0], close_ts(DAYS[0]))])
        assert s.status == "UNAVAILABLE:AMBIGUOUS_SAME_KNOWN_AT"
    s1 = SignalPoint(1, "s", 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", SRC)
    s2 = replace(s1, value=2.0)
    uni = Universe("U", (Membership(1, date(2000, 1, 1)),), True, SRC)
    for sigs in ([s1, s2], [s2, s1]):  # RR-07: refused in either order (was: larger value)
        q = Dataset("NYSE", [], [instrument(1)], uni, sigs).query(1, ["s"], close_ts(DAYS[1]))
        assert "s" not in q.values and q.ambiguous_rejected == 1


def test_rr_07_conflicting_signal_values_known_at_the_same_time_are_refused() -> None:
    s1 = SignalPoint(1, "s", 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", SRC)
    s2 = replace(s1, value=5.0)  # same observation, same known_at, same vintage
    uni = Universe("U", (Membership(1, date(2000, 1, 1)),), True, SRC)
    for sigs in ([s1, s2], [s2, s1]):
        q = Dataset("NYSE", [], [instrument(1)], uni, sigs).query(1, ["s"], close_ts(DAYS[1]))
        assert "s" not in q.values and q.ambiguous_rejected == 1  # never the larger value
    newer = replace(s1, vintage="v2", value=7.0)  # a later vintage is a real revision, not a tie
    rev = Dataset("NYSE", [], [instrument(1)], uni, [s1, s2, newer])
    q = rev.query(1, ["s"], close_ts(DAYS[1]))
    assert q.values["s"].point.value == 7.0 and q.ambiguous_rejected == 0


def test_rr_07_ambiguous_signals_make_a_run_partial_with_a_warning() -> None:
    base = single_stock([100.0] * 8)
    sigs = list(base.signals)
    dup = [replace(p, value=p.value + 1.0) for p in sigs if p.observation_date == DAYS[3]]
    d = Dataset("NYSE", base.bars, base.instruments, base.universe, sigs + dup)
    r = run_backtest(EVERY, d, ZERO_COST, cfg(DAYS[0], DAYS[7]))
    assert dup and r.pit["signals_refused_ambiguous"] >= 1
    assert r.status is Status.PARTIAL and any(w.startswith("SIGNAL_AMBIGUOUS") for w in r.warnings)


def test_rr_10_unapplied_corporate_action_makes_the_run_partial() -> None:
    base = single_stock([100.0] * 8)
    act = CorporateAction(1, DAYS[3], "SPLIT", 2.0, None)  # known_at missing -> not applied
    d = Dataset("NYSE", base.bars, base.instruments, base.universe, base.signals, [act])
    r = run_backtest(replace(ALWAYS, rebalance_every=100), d, ZERO_COST, cfg(DAYS[0], DAYS[7]))
    assert r.status is Status.PARTIAL
    assert any(w.startswith("CORPORATE_ACTION_NOT_APPLIED") for w in r.warnings)
    clean = run_backtest(replace(ALWAYS, rebalance_every=100), base, ZERO_COST,
                         cfg(DAYS[0], DAYS[7]))  # fmt: skip
    assert clean.status is Status.OK


def test_r7_05_holdout_longer_than_the_sample_is_rejected() -> None:
    def build(p: Any) -> StrategySpec:
        return momentum_spec()

    c = WalkForwardConfig(train_sessions=10, test_sessions=5, holdout_sessions=50)
    with pytest.raises(ValueError, match="holdout_sessions"):
        walk_forward(build, [{}], world(n=2), ZERO_COST, DAYS[0], DAYS[39], c)


def test_r7_06_fill_price_is_never_negative_and_zero_volume_does_not_fill() -> None:
    m = CostModel(impact_coeff=1.0, max_participation=1.0)
    assert simulate_fill(m, -1, 1000.0, 10.0, 1000.0).shares == 0
    assert simulate_fill(CostModel(max_participation=None), 1, 1e6, 10.0, 0.0).shares == 0
    ok = simulate_fill(CostModel(), 1, 10.0, 10.0, 1e6)
    assert ok.shares == 10 and ok.price > 0


@pytest.mark.parametrize(
    ("name", "source"), [("Valuation.score", SRC), ("s", "PHASE6-VALUATION:v1")]
)
def test_r7_07_phase6_namespace_check_ignores_case(name: str, source: str) -> None:
    with pytest.raises(ValueError, match="Phase 6"):
        SignalPoint(1, name, 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", source, Trust.VERIFIED)


@pytest.mark.parametrize("trials", [0, -3, 2.5, "3", True])
def test_r7_08_counts_must_be_ints(trials: Any) -> None:
    r = run_backtest(ALWAYS, single_stock([100.0] * 5), ZERO_COST,
                     cfg(DAYS[0], DAYS[4], trials=trials))  # fmt: skip
    assert r.status is Status.INVALID_INPUT


@pytest.mark.parametrize("kw", [{"max_positions": 2.5}, {"rebalance_every": True},
                                {"rebalance_every": 1.5}])  # fmt: skip
def test_r7_08_strategy_counts_must_be_ints(kw: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="must be an int"):
        StrategySpec("Z", "1", (Rule("s", ">", 0.0),), None, **(dict(max_positions=1,
                     rebalance_every=1) | kw))  # fmt: skip


def test_rr_p2_huge_int_is_not_finite_and_does_not_raise() -> None:
    from pqp.backtest.types import finite

    assert not finite(10**400) and finite(10**6) and not finite(True)


def test_rr_07_ambiguous_instrument_signal_does_not_fall_back_to_the_market_signal() -> None:
    from pqp.backtest.types import MARKET

    s1 = SignalPoint(1, "s", 1.0, DAYS[0], close_ts(DAYS[0]), None, "v1", SRC)
    mkt = replace(s1, instrument_id=MARKET, value=9.0)
    uni = Universe("U", (Membership(1, date(2000, 1, 1)),), True, SRC)
    d = Dataset("NYSE", [], [instrument(1)], uni, [s1, replace(s1, value=5.0), mkt])
    q = d.query(1, ["s"], close_ts(DAYS[1]))
    assert "s" not in q.values and q.ambiguous_rejected == 1  # not silently replaced by 9.0
    only_mkt = Dataset("NYSE", [], [instrument(1)], uni, [mkt]).query(1, ["s"], close_ts(DAYS[1]))
    assert only_mkt.values["s"].point.value == 9.0  # the normal market-level fallback still works


def test_rr_07_ambiguous_action_on_a_held_name_is_disclosed_and_partial() -> None:
    k = close_ts(DAYS[0])
    acts = [
        CorporateAction(1, DAYS[3], "SPLIT", 2.0, k),
        CorporateAction(1, DAYS[3], "SPLIT", 3.0, k),
    ]
    base = single_stock([100.0] * 8)
    d = Dataset("NYSE", base.bars, base.instruments, base.universe, base.signals, acts)
    r = run_backtest(replace(ALWAYS, rebalance_every=100), d, ZERO_COST, cfg(DAYS[0], DAYS[7]))
    assert r.pit["actions_refused_ambiguous"] == 1
    assert any(w.startswith("CORPORATE_ACTION_NOT_APPLIED") for w in r.warnings)
    assert r.status is Status.PARTIAL
