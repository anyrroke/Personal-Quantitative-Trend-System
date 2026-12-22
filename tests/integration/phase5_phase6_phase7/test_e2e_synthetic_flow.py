"""END-TO-END SYNTHETIC-DATA INTEGRATION TEST - NOT real-market validation.

One artificial world flows through all three phases: Phase 5 computes momentum / entry safety
(pqp.factors) and regime / market risk (pqp.intelligence) every decision evening; Phase 6 values
one instrument (pqp.valuation) and its record enters through the production adapter as
UNVERIFIED; Phase 7 back-tests, walk-forwards and records the run. Every price, score and
fundamental is SYNTHETIC-TEST-DATA; nothing here says anything about real markets.
"""

from dataclasses import replace
from datetime import UTC, datetime
from functools import cache

from pqp.backtest import data as data_mod
from pqp.backtest.adapters import phase6_valuation_signals
from pqp.backtest.costs import CostModel
from pqp.backtest.data import SignalPoint
from pqp.backtest.engine import BacktestConfig, BacktestResult, run_backtest
from pqp.backtest.record import build_record
from pqp.backtest.robustness import regime_breakdown
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import MARKET, NO_TRADING, Status, Trust
from pqp.backtest.validation import WalkForwardConfig, walk_forward
from pqp.valuation.report import backtest_record, build_report
from tests.integration.phase5_phase6_phase7.contracts import SRC, Chain, build_chain, close_of
from tests.unit.factors.synthetic import after_close
from tests.unit.phase6.fixtures import NORMAL, scenarios

RUN_AS_OF = datetime(2026, 11, 27, tzinfo=UTC)
TRUSTED = StrategySpec(
    "ZZ-E2E-P5", "1.0",
    (Rule("p5.momentum", ">=", 40.0), Rule("p5.market_risk_level", "<=", 2.0)),
    "p5.momentum", 2, 21, params={"momentum_min": 40.0, "risk_max": 2.0},
)  # fmt: skip
VAL_RULE = Rule("valuation.valuation_score", ">", 0.0)
WITH_VALUATION = replace(TRUSTED, strategy_id="ZZ-E2E-P5-P6", rules=(*TRUSTED.rules, VAL_RULE))


@cache
def chain() -> Chain:
    probe = build_chain()
    d = probe.decisions[3]
    prev = probe.days[probe.days.index(d) - 1]
    as_of = after_close(prev)
    rec = backtest_record(build_report(NORMAL.view(as_of), *scenarios())) | {"symbol": "ZZE2E1"}
    res = phase6_valuation_signals([rec], {"ZZE2E1": 1})
    assert res.signals and all(s.trust is Trust.UNVERIFIED for s in res.signals)
    return build_chain(extra_signals=res.signals)


def run(spec: StrategySpec, c: Chain) -> BacktestResult:
    return run_backtest(spec, c.dataset, CostModel(), BacktestConfig(c.days[0], c.days[-1]))


def test_synthetic_e2e_dataset_is_synthetic_and_complete() -> None:
    c = chain()
    assert all(b.source == SRC for b in c.dataset.bars)
    assert c.dataset.benchmark is not None and c.dataset.benchmark.source == SRC
    names = c.dataset.signal_names()
    assert {"p5.momentum", "p5.entry_safety", "p5.market_risk_level",
            "p5.regime_risk_off"} <= names  # fmt: skip
    assert any(n.startswith("valuation.") for n in names)
    assert len(c.decisions) == 12 and len(c.days) == 252


def test_synthetic_e2e_trusted_run_uses_only_known_phase5_signals(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    seen: list[tuple[SignalPoint, datetime]] = []
    orig = data_mod.Dataset.query

    def spy(self, inst, names, t, **kw):  # type: ignore[no-untyped-def]
        q = orig(self, inst, names, t, **kw)
        seen.extend((v.point, t) for v in q.values.values())
        return q

    monkeypatch.setattr(data_mod.Dataset, "query", spy)
    c = chain()
    r = run(TRUSTED, c)
    assert r.status is Status.OK and r.note == NO_TRADING and seen
    for p, t in seen:
        assert p.known_at is not None and p.known_at <= t and p.observation_date <= t.date()
        assert p.trust is Trust.VERIFIED and p.source.startswith("phase5-intelligence")
    assert not r.unverified_inputs_used and r.pit["unverified_ignored"] == 0
    assert r.benchmark_status == "PIT_COMPLETE" and regime_breakdown(r) is not None


def test_synthetic_e2e_phase5_risk_gate_blocks_entries_in_high_risk_months() -> None:
    c = chain()
    r = run(TRUSTED, c)
    high = {d for d, _, lvl in c.regimes if lvl in ("R3", "R4")}
    assert high, "the BEAR scenario must contain high-risk decision dates"
    for o in r.orders:
        if o.side == "BUY":
            decided = c.days[c.days.index(datetime.fromisoformat(o.session).date()) - 1]
            assert decided not in high
    sold_or_none = [o for o in r.orders if o.side == "SELL"]
    assert r.metrics is not None and (sold_or_none or not r.orders)


def test_synthetic_e2e_phase6_disabled_then_flagged_when_enabled() -> None:
    c = chain()
    off = run(WITH_VALUATION, c)
    assert not off.orders and off.pit["unverified_ignored"] > 0 and not off.unverified_inputs_used
    on_spec = replace(WITH_VALUATION, allow_unverified=True)
    on = run(on_spec, c)
    # "used" = read by a decision (whether or not a trade followed): always flagged
    assert on.unverified_inputs_used and on.pit["unverified_ignored"] == 0
    assert any(w.startswith("UNVERIFIED_INPUTS") for w in on.warnings)
    rec = build_record(off, WITH_VALUATION, CostModel(), BacktestConfig(c.days[0], c.days[-1]),
                       RUN_AS_OF)  # fmt: skip
    gate = rec["sections"]["4_data_completeness"]["unverified_inputs"]  # type: ignore[index]
    assert gate["phase6_valuation_default"] == "DISABLED" and gate["used"] is False


def test_synthetic_e2e_walk_forward_and_record() -> None:
    c = chain()

    def build(p):  # type: ignore[no-untyped-def]
        gate = Rule("p5.momentum", ">=", float(p["m"]))
        return replace(TRUSTED, params={"momentum_min": p["m"]}, rules=(gate, TRUSTED.rules[1]))

    wf = walk_forward(build, [{"m": 30.0}, {"m": 50.0}], c.dataset, CostModel(), c.days[0],
                      c.days[-1], WalkForwardConfig(84, 42, holdout_sessions=42,
                                                    min_holdout_sessions=21))  # fmt: skip
    assert wf.windows and wf.total_trials == 2 * len(wf.windows)
    assert all(w.train[1] < w.test[0] for w in wf.windows)
    r = run(TRUSTED, c)
    rec = build_record(r, TRUSTED, CostModel(), BacktestConfig(c.days[0], c.days[-1]), RUN_AS_OF,
                       code_version="synthetic-e2e", walk_forward=wf)  # fmt: skip
    assert rec["data"]["fingerprint"] == c.dataset.fingerprint()  # type: ignore[index]
    assert rec["benchmark"] == {"status": "PIT_COMPLETE", "used": True}
    assert rec["sections"]["2_out_of_sample"]["windows"] == len(wf.windows)  # type: ignore[index]
    assert "does not predict future returns" in " ".join(rec["limitations"])  # type: ignore[arg-type]


def test_synthetic_e2e_is_deterministic_and_market_signals_are_market_level() -> None:
    c = chain()
    assert run(TRUSTED, c) == run(TRUSTED, c)
    market = [s for s in c.dataset.signals if s.name.startswith("p5.market")]
    assert market and all(s.instrument_id == MARKET for s in market)
    assert all(s.known_at is not None and s.known_at > close_of(s.observation_date)
               for s in market)  # computed the evening after the close  # fmt: skip
