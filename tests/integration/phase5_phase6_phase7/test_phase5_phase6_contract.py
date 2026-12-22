"""Phase 5 <-> Phase 6 contract (SYNTHETIC-DATA integration test; not real-market validation).

The only data flow between the two phases is Phase 6 -> Phase 5: `to_opportunity_valuation`
feeds P/E and its PIT history into `pqp.intelligence.opportunity.detect`. Phase 6 takes no Phase 5
input (Momentum / Entry Safety / Regime are deliberately not valuation inputs).
"""

import inspect
import math
from dataclasses import fields, replace
from datetime import timedelta

import pytest

from pqp.intelligence.opportunity import detect
from pqp.valuation.contract import ValuationInput, point_in_time
from pqp.valuation.report import backtest_record, build_report, to_opportunity_valuation
from pqp.valuation.types import NO_ADVICE, ValuationStatus
from tests.unit.phase5.test_opportunity import CTX, dual, mtf, pat
from tests.unit.phase6.fixtures import (
    AS_OF,
    FY,
    HIGH_GROWTH,
    LOSS_MAKING,
    NORMAL,
    Co,
    d,
    history,
    scenarios,
)

PHASE5_WORDS = ("momentum", "safety", "regime", "risk", "opportunity", "dual")


def rich_pe_history(co: Co) -> Co:
    return replace(co, history=history("pe", [5.0 + 0.2 * i for i in range(30)]))


def test_phase6_takes_no_phase5_input() -> None:
    params = set(inspect.signature(build_report).parameters)
    assert params == {"view", "bear", "base", "bull", "peers", "support"}
    names = {f.name for f in fields(ValuationInput)}
    assert not {n for n in names if any(w in n for w in PHASE5_WORDS)}


def test_high_momentum_does_not_mean_undervalued() -> None:
    expensive = rich_pe_history(replace(HIGH_GROWTH, price=900.0))
    v = expensive.view()
    rep = build_report(v, *scenarios())
    assert rep.valuation_status in (ValuationStatus.OVERVALUED,
                                    ValuationStatus.SEVERELY_OVERVALUED)  # fmt: skip
    d1 = pat(breakout="BREAKOUT", breakout_level=99.0, volume_state="VOLUME_CONFIRMED_UP",
             relative_volume=2.0)  # fmt: skip
    opps = detect("ZZVAL", AS_OF, dual(momentum=95.0), mtf(d1), CTX,
                  valuation=to_opportunity_valuation(v, rep))  # fmt: skip
    assert opps and all(o.momentum_score == 95.0 for o in opps)
    assert all(any("valuation rich" in r for r in o.risk_evidence) for o in opps)
    assert backtest_record(rep)["valuation_status"] == rep.valuation_status.value  # unchanged


def test_undervalued_does_not_mean_buy() -> None:
    cheap = Co(revenue=(1000.0, 980.0, 960.0), op_margin=(0.06, 0.05, 0.05),
               ocf_pct=(0.06, 0.05, 0.05), price=3.0, price_1y_ago=4.0)  # fmt: skip
    v = cheap.view()
    rep = build_report(v, *scenarios(base_growth=0.0, base_margin=0.06))
    assert rep.valuation_status is ValuationStatus.UNDERVALUED and rep.note == NO_ADVICE
    flat = pat(trend="FLAT", rsi=50.0, last_close=3.0, ema_fast=3.5, atr=0.1)
    opps = detect("ZZCHEAP", AS_OF, dual(momentum=30.0), mtf(flat), CTX,
                  valuation=to_opportunity_valuation(v, rep))  # fmt: skip
    assert opps == []  # cheapness alone never creates an opportunity, let alone an order
    assert "not a buy or sell instruction" in rep.note


def test_phase5_scores_cannot_override_the_phase6_conclusion() -> None:
    v = rich_pe_history(NORMAL).view()
    rep = build_report(v, *scenarios())
    before = backtest_record(rep)
    for m, s in ((99.0, 99.0), (1.0, 1.0), (None, None)):
        detect("ZZVAL", AS_OF, dual(momentum=m, safety=s), mtf(pat(squeeze=True)), CTX,
               valuation=to_opportunity_valuation(v, rep))  # fmt: skip
    assert backtest_record(rep) == before
    assert build_report(v, *scenarios()) == rep  # deterministic and independent of Phase 5


def test_missing_valuation_reaches_phase5_as_missing_not_normal() -> None:
    v = LOSS_MAKING.view()
    rep = build_report(v, *scenarios(base_margin=0.05))
    assert to_opportunity_valuation(v, rep) == {}
    o = detect("ZZLOSS", AS_OF, dual(), mtf(pat(squeeze=True)), CTX,
               valuation=to_opportunity_valuation(v, rep))[0]  # fmt: skip
    assert "valuation data MISSING (fundamentals not connected)" in o.risk_evidence
    none = detect("ZZLOSS", AS_OF, dual(), mtf(pat(squeeze=True)), CTX)[0]
    assert "valuation data MISSING (fundamentals not connected)" in none.risk_evidence


def test_phase6_insufficient_data_never_becomes_a_verdict_downstream() -> None:
    later = point_in_time(NORMAL.input(AS_OF), AS_OF - timedelta(days=200))  # price is future
    rep = build_report(later, *scenarios())
    assert rep.valuation_status is ValuationStatus.INSUFFICIENT_DATA
    rec = backtest_record(rep)
    assert rec["valuation_score"] is None and rec["status"] == "INSUFFICIENT_DATA"
    assert to_opportunity_valuation(later, rep) == {}


def test_evidence_confidence_and_data_completeness_stay_separate() -> None:
    co = replace(NORMAL, price=15.0)
    inp = co.input()
    periods = list(inp.periods)
    vals = dict(periods[2].values)
    vals["cash"] = d(300.0, FY[2], known=False)  # published only: PIT incomplete
    periods[2] = replace(periods[2], values=vals)
    rep = build_report(point_in_time(replace(inp, periods=periods), AS_OF), *scenarios())
    assert rep.data_completeness == 1.0 and rep.valuation_confidence < rep.data_completeness
    fresh = detect("ZZVAL", AS_OF, dual(), mtf(pat(squeeze=True)), CTX)[0]
    old_ctx = replace(CTX, data_as_of=AS_OF - timedelta(days=30))  # same inputs, stale data
    stale = detect("ZZVAL", AS_OF, dual(), mtf(pat(squeeze=True)), old_ctx)[0]
    assert stale.data_completeness == fresh.data_completeness  # completeness unchanged ...
    assert stale.confidence.timeliness < fresh.confidence.timeliness  # ... evidence weaker
    assert stale.confidence.overall < fresh.confidence.overall


def test_phase6_pit_filter_holds_through_the_phase5_interface() -> None:
    future = history("pe", [99.0], end=AS_OF.date() + timedelta(days=30))  # observed later
    co = replace(NORMAL, history=history("pe", [10.0] * 25) + future)
    v = co.view()
    val = to_opportunity_valuation(v, build_report(v, *scenarios()))
    assert 99.0 not in val["pe_history"]  # type: ignore[operator]
    with pytest.raises(ValueError, match="finite"):
        d(math.nan, FY[2])  # a non-finite fundamental cannot even be constructed


def test_finding_x01_stale_valuation_caveat_not_surfaced_by_phase5() -> None:
    """X-01 (P2, cross-phase, recorded - Phase 5 / 6 source unchanged): detect() reads only
    P/E and its history from the Phase 6 mapping. A STALE / low-confidence valuation therefore
    reaches Phase 5 without its caveat. This test pins the current behaviour."""
    late = AS_OF + timedelta(days=400)
    v = point_in_time(rich_pe_history(NORMAL).input(AS_OF), late)
    rep = build_report(v, *scenarios())
    assert "STALE_FINANCIALS" in rep.flags
    val = to_opportunity_valuation(v, rep)
    assert val and rep.valuation_confidence == val["valuation_confidence"]  # carried, unused
    o = detect("ZZVAL", late, dual(), mtf(pat(squeeze=True)), CTX, valuation=val)[0]
    joined = " | ".join(o.risk_evidence).lower()
    assert "stale" not in joined and "confidence" not in joined  # caveat dropped (X-01)


def test_finding_x02_non_finite_pe_passed_straight_to_phase5_not_flagged() -> None:
    """X-02 (P2, Phase 5, recorded - not fixed): a caller that bypasses Phase 6 and hands
    detect() a NaN P/E gets neither "valuation rich" nor "valuation data MISSING": NaN compares
    False, so the input is silently treated as present and unremarkable. Through Phase 6 this
    cannot happen (to_opportunity_valuation only passes an OK, finite P/E)."""
    val = {"pe": math.nan, "pe_history": [10.0] * 30}
    o = detect("ZZNAN", AS_OF, dual(), mtf(pat(squeeze=True)), CTX, valuation=val)[0]
    joined = " | ".join(o.risk_evidence)
    assert "valuation rich" not in joined and "valuation data MISSING" not in joined
