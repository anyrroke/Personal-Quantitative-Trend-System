"""Phase 5 -> Phase 7 contract (SYNTHETIC-DATA integration test; not real-market validation).

Phase 7 has no production adapter for Phase 5 outputs (see contracts.py); these tests check
that Phase 5 scores, regime and market risk, mapped by the test-side contract, keep their
meaning inside the Phase 7 engine: missing is never 0, timestamps and sources survive, decisions
only use what was known, risk warnings are not turned into "normal", and signal generation
time, decision time and fill time stay distinct.
"""

from dataclasses import replace

import pytest

from pqp.backtest.data import Dataset, SignalPoint
from pqp.backtest.engine import run_backtest
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import MARKET
from pqp.intelligence.risk import RiskLevel, market_risk
from tests.integration.phase5_phase6_phase7.contracts import (
    P5_SOURCE,
    dual_signals,
    market_signals,
)
from tests.unit.factors.synthetic import after_close
from tests.unit.phase5.market_synthetic import build
from tests.unit.phase5.test_opportunity import base_dual
from tests.unit.phase7.fixtures import ZERO_COST, cfg, close_ts, sessions, single_stock

DAYS = sessions()
GATE = StrategySpec("ZZ-P5", "1", (Rule("p5.momentum", ">=", 0.0),), "p5.momentum", 1, 1)


def with_signals(points: list[SignalPoint], n: int = 30) -> Dataset:
    base = single_stock([100.0] * n)
    return Dataset(base.calendar_code, base.bars, base.instruments, base.universe, points)


def scores(momentum: float | None, safety: float | None = 60.0):  # type: ignore[no-untyped-def]
    d = base_dual()
    return replace(d, momentum=replace(d.momentum, score=momentum),
                   entry_safety=replace(d.entry_safety, score=safety))  # fmt: skip


def test_mapping_keeps_value_time_source_and_version() -> None:
    as_of = after_close(DAYS[3])
    m = dual_signals(1, scores(72.5, 61.0), DAYS[3], as_of)
    by = {s.name: s for s in m.signals}
    assert by["p5.momentum"].value == 72.5 and by["p5.entry_safety"].value == 61.0
    for s in m.signals:
        assert s.known_at == as_of and s.observation_date == DAYS[3]
        assert s.source.startswith(P5_SOURCE) and s.vintage.startswith("factors-")
    q = with_signals(m.signals).query(1, ["p5.momentum"], close_ts(DAYS[4]))
    assert q.values["p5.momentum"].point.source == by["p5.momentum"].source
    assert q.values["p5.momentum"].proof == "KNOWN"


def test_missing_phase5_score_is_never_zero() -> None:
    m = dual_signals(1, scores(None), DAYS[3], after_close(DAYS[3]))
    assert ("p5.momentum", "MISSING") in m.missing
    assert [s.name for s in m.signals] == ["p5.entry_safety"]
    r = run_backtest(GATE, with_signals(m.signals), ZERO_COST, cfg(DAYS[0], DAYS[20]))
    assert not r.orders and r.pit["missing_signal"] > 0  # ">= 0" would pass a fake 0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_phase5_score_never_becomes_a_signal(bad: float) -> None:
    m = dual_signals(1, scores(bad), DAYS[3], after_close(DAYS[3]))
    assert ("p5.momentum", "NON_FINITE") in m.missing
    with pytest.raises(ValueError, match="finite"):
        SignalPoint(1, "p5.momentum", bad, DAYS[3], after_close(DAYS[3]))


def test_signal_time_decision_time_and_fill_time_are_distinct() -> None:
    """A score computed one hour after the close of day k (Phase 5 as_of) is not known at that
    close: the first decision that may use it is the close of day k+1, the fill is the open of
    day k+2."""
    k = 5
    pts = dual_signals(1, scores(70.0), DAYS[k], after_close(DAYS[k])).signals
    r = run_backtest(GATE, with_signals(pts), ZERO_COST, cfg(DAYS[0], DAYS[20]))
    buy = r.orders[0]
    assert buy.side == "BUY" and buy.session == DAYS[k + 2].isoformat()
    known = pts[0].known_at
    assert known is not None and close_ts(DAYS[k]) < known < close_ts(DAYS[k + 1])
    assert r.pit["future_rejected"] > 0  # day-k close: the point existed but was not known yet


def test_market_risk_insufficient_data_is_missing_not_r0() -> None:
    mk = build("BULL")
    short = replace(mk.inp, as_of=after_close(mk.days[30]))  # 31 bars: too little history
    from pqp.intelligence.regime import analyse

    rep = analyse(short)
    risk = market_risk(rep)
    assert risk.level is None and risk.status == "INSUFFICIENT_DATA"
    m = market_signals(rep, risk, mk.days[30])
    assert ("p5.market_risk_level", "INSUFFICIENT_DATA") in m.missing
    assert all(s.name != "p5.market_risk_level" for s in m.signals)
    gate = StrategySpec("ZZ-RISK", "1", (Rule("p5.market_risk_level", "<=", 1.0),), None, 1, 1)
    pts = [replace(s, observation_date=DAYS[2], known_at=close_ts(DAYS[2])) for s in m.signals]
    r = run_backtest(gate, with_signals(pts), ZERO_COST, cfg(DAYS[0], DAYS[20]))
    assert not r.orders and r.pit["missing_signal"] > 0  # unknown risk never passes as "low"


@pytest.mark.parametrize(("level", "bought"), [(RiskLevel.R0, True), (RiskLevel.R3, False)])
def test_market_risk_warning_gates_entries(level: RiskLevel, bought: bool) -> None:
    p = SignalPoint(MARKET, "p5.market_risk_level", float(int(level)), DAYS[2],
                    close_ts(DAYS[2]), None, "risk-v1", f"{P5_SOURCE}:risk-v1")  # fmt: skip
    gate = StrategySpec("ZZ-RISK", "1", (Rule("p5.market_risk_level", "<=", 1.0),), None, 1, 1)
    r = run_backtest(gate, with_signals([p]), ZERO_COST, cfg(DAYS[0], DAYS[20]))
    assert bool(r.orders) is bought


def test_only_data_known_at_the_decision_is_used() -> None:
    """Phase 5 regime at as_of uses only bars <= as_of; changing later market data changes
    neither the Phase 5 output for that date nor the Phase 7 decision built on it."""
    from pqp.intelligence.regime import analyse

    mk = build("CRASH_REPLAY")
    cut = mk.days[400]
    a = analyse(replace(mk.inp, as_of=after_close(cut)))
    spx = mk.inp.indices["SPX"]
    poisoned = replace(spx, bars=tuple(b if b.ts <= after_close(cut) else replace(
        b, close=b.close * 0.1, low=b.low * 0.1, open=b.open * 0.1, high=b.high * 0.1)
        for b in spx.bars))  # fmt: skip
    b = analyse(replace(mk.inp, as_of=after_close(cut), indices={**mk.inp.indices,
                                                                  "SPX": poisoned}))  # fmt: skip
    assert a.primary == b.primary and a.observations == b.observations
    assert market_signals(a, market_risk(a), cut).signals == market_signals(
        b, market_risk(b), cut).signals  # fmt: skip


def test_finding_x03_unused_phase5_risk_signal_not_reported_by_the_backtest() -> None:
    """X-03 (P2, Phase 7, recorded - not fixed): a Phase 5 risk warning present in the dataset
    but not referenced by the strategy leaves no trace in the back-test result or record (the
    engine only queries the strategy's own signals). This test pins the current behaviour."""
    warn = SignalPoint(MARKET, "p5.market_risk_level", 4.0, DAYS[2], close_ts(DAYS[2]), None,
                       "risk-v1", f"{P5_SOURCE}:risk-v1")  # fmt: skip
    always = [SignalPoint(1, "p5.momentum", 70.0, d, close_ts(d)) for d in DAYS[:20]]
    r = run_backtest(GATE, with_signals([warn, *always]), ZERO_COST, cfg(DAYS[0], DAYS[19]))
    assert r.orders  # bought despite an R4 market warning the strategy did not reference
    assert not any("risk" in w.lower() for w in r.warnings)
