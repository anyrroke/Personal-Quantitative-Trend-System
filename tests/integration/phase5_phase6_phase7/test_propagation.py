"""Missing data, non-finite numbers and status propagation across Phase 5, 6 and 7
(SYNTHETIC-DATA integration test; not real-market validation)."""

import math
from dataclasses import replace

import pytest

from pqp.backtest.adapters import FIELDS, phase6_valuation_signals
from pqp.backtest.data import SignalPoint
from pqp.backtest.engine import run_backtest
from pqp.backtest.record import build_record
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import CALIBRATION, PHASE6_REVIEW_STATUS, Trust
from pqp.intelligence.risk import market_risk, portfolio_risk
from pqp.intelligence.types import SignalStatus
from pqp.valuation.contract import Datum
from pqp.valuation.dcf import run_dcf
from pqp.valuation.report import backtest_record, build_report
from pqp.valuation.types import Status, ValuationStatus
from tests.integration.phase5_phase6_phase7.contracts import dual_signals
from tests.unit.factors.synthetic import after_close
from tests.unit.phase5.market_synthetic import build
from tests.unit.phase5.test_opportunity import CTX, base_dual, dual, mtf, pat
from tests.unit.phase6.fixtures import AS_OF, LOSS_MAKING, NORMAL, assumptions, scenarios
from tests.unit.phase7.fixtures import ZERO_COST, cfg, close_ts, sessions, world

DAYS = sessions()


# ---- missing data ------------------------------------------------------------------------


def test_missing_data_stays_missing_through_the_chain() -> None:
    from pqp.intelligence.opportunity import detect

    o = detect("ZZ", AS_OF, dual(momentum=None, safety=None), mtf(pat(squeeze=True)), CTX)[0]
    assert o.momentum_score is None and o.entry_safety_score is None
    assert o.status is SignalStatus.INSUFFICIENT_DATA or o.data_completeness < 1.0
    rep = build_report(LOSS_MAKING.view(), *scenarios(base_margin=0.05))
    rec = backtest_record(rep)
    missing_fields = [f for f in FIELDS if rec[f] is None]
    res = phase6_valuation_signals([rec], {"ZZVAL": 1})
    assert {s.name for s in res.signals}.isdisjoint({f"valuation.{f}" for f in missing_fields})
    m = dual_signals(1, replace(base_dual(), momentum=replace(base_dual().momentum, score=None)),
                     DAYS[2], after_close(DAYS[2]))  # fmt: skip
    assert ("p5.momentum", "MISSING") in m.missing


def test_missing_benchmark_and_portfolio_risk_are_explicit() -> None:
    r = run_backtest(StrategySpec("ZZ", "1", (Rule("momentum", ">", -1.0),), None, 2, 21),
                     world(n=2, benchmark=False), ZERO_COST, cfg(DAYS[0], DAYS[100]))  # fmt: skip
    assert r.benchmark_status == "NOT_SUPPLIED" and r.metrics is not None
    assert r.metrics.relative_return is None and r.metrics.benchmark_total_return is None
    pr = portfolio_risk(AS_OF)
    assert pr.status == "DEFERRED" and pr.level is None  # never "R0 / normal"


# ---- non-finite numbers -------------------------------------------------------------------


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_is_refused_at_each_entry(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        Datum(bad)  # Phase 6 input
    with pytest.raises(ValueError, match="finite"):
        SignalPoint(1, "s", bad, DAYS[0], close_ts(DAYS[0]))  # Phase 7 input
    m = dual_signals(1, replace(base_dual(), momentum=replace(base_dual().momentum, score=bad)),
                     DAYS[2], after_close(DAYS[2]))  # fmt: skip
    assert ("p5.momentum", "NON_FINITE") in m.missing  # Phase 5 -> 7 contract
    rec = backtest_record(build_report(NORMAL.view(), *scenarios())) | dict.fromkeys(FIELDS, bad)
    assert phase6_valuation_signals([rec], {"ZZVAL": 1}).signals == ()  # Phase 6 -> 7


def test_non_finite_intermediate_dcf_is_not_ok_and_never_reaches_phase7() -> None:
    dcf = run_dcf(NORMAL.view(), assumptions(growth=1e200))  # forecast overflows
    assert dcf.status is not Status.OK
    sc = scenarios()
    bear, base, bull = (replace(s, dcf=assumptions(growth=1e200)) for s in sc)
    rep = build_report(NORMAL.view(), bear, base, bull)
    rec = backtest_record(rep)
    assert all(v is None or not isinstance(v, float) or math.isfinite(v)
               for k, v in rec.items() if k in FIELDS)  # fmt: skip
    signals = phase6_valuation_signals([rec], {"ZZVAL": 1}).signals
    assert all(math.isfinite(s.value) for s in signals)


# ---- status propagation -------------------------------------------------------------------


def test_unvalidated_and_unverified_statuses_propagate() -> None:
    from pqp.intelligence.opportunity import detect

    o = detect("ZZ", AS_OF, dual(), mtf(pat(squeeze=True)), CTX)[0]
    assert o.confidence.status in (SignalStatus.UNVERIFIED_SIGNAL, SignalStatus.INSUFFICIENT_DATA)
    assert any("UNVALIDATED" in x for x in o.confidence.reasons)
    mk = build("BULL")
    from pqp.intelligence.regime import analyse

    reg = analyse(replace(mk.inp, as_of=after_close(mk.days[-1])))
    assert reg.calibration == "UNVALIDATED" and market_risk(reg).calibration == "UNVALIDATED"
    rep = build_report(NORMAL.view(), *scenarios())
    assert rep.calibration == "UNVALIDATED" and "NOT_PERFORMED" in rep.real_pit_validation
    res = phase6_valuation_signals([backtest_record(rep)], {"ZZVAL": 1})
    assert res.review_status == PHASE6_REVIEW_STATUS
    assert {s.trust for s in res.signals} == {Trust.UNVERIFIED}
    spec = StrategySpec("ZZ", "1", (Rule("momentum", ">", -1.0),), None, 2, 21)
    r = run_backtest(spec, world(n=2), ZERO_COST, cfg(DAYS[0], DAYS[60]))
    rec = build_record(r, spec, ZERO_COST, cfg(DAYS[0], DAYS[60]),
                       after_close(DAYS[60]))  # fmt: skip
    assert spec.calibration == rec["calibration"] == CALIBRATION == "UNVALIDATED"
    assert "no order is sent" in str(rec["note"])


def test_finding_t20_insufficient_report_still_emits_unverified_side_scores() -> None:
    """T-20 (P2, Phase 7 adapter, recorded - not fixed): the adapter checks mode, PIT status,
    symbol, as_of and finiteness, but not the report `status`. An INSUFFICIENT_DATA report keeps
    valuation_score None (no verdict), yet its finite side scores (fundamentals quality, bubble)
    still enter Phase 7 - only as UNVERIFIED and DISABLED by default. Pins current behaviour."""
    rep = build_report(LOSS_MAKING.view(), *scenarios(base_margin=0.05))
    rec = backtest_record(rep)
    assert rec["status"] == rec["valuation_status"] == ValuationStatus.INSUFFICIENT_DATA.value
    assert rec["valuation_score"] is None
    res = phase6_valuation_signals([rec], {"ZZVAL": 1})
    names = {s.name for s in res.signals}
    assert "valuation.valuation_score" not in names
    assert "valuation.fundamentals_quality" in names and res.rejected == ()
    assert all(s.trust is Trust.UNVERIFIED for s in res.signals)


def test_reproducibility_fingerprints_follow_inputs_and_switches() -> None:
    spec = StrategySpec("ZZ", "1", (Rule("momentum", ">", -1.0),), None, 2, 21)
    assert spec.fingerprint() == replace(spec).fingerprint()
    assert spec.fingerprint() != replace(spec, version="2").fingerprint()
    assert spec.fingerprint() != replace(spec, allow_unverified=True).fingerprint()
    a, b = world(n=2), world(n=2, seed=5)
    assert a.fingerprint() == world(n=2).fingerprint() != b.fingerprint()
    r = run_backtest(spec, a, ZERO_COST, cfg(DAYS[0], DAYS[60]))
    rec = build_record(r, spec, ZERO_COST, cfg(DAYS[0], DAYS[60]), after_close(DAYS[60]),
                       code_version="pqp-test-build")  # fmt: skip
    assert rec["data"]["fingerprint"] == a.fingerprint()  # type: ignore[index]
    assert rec["strategy"]["fingerprint"] == spec.fingerprint()  # type: ignore[index]
    assert rec["code_version"] == "pqp-test-build"
