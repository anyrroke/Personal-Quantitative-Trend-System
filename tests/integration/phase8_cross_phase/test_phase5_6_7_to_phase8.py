"""Phase 5 / 6 / 7 -> Phase 8 cross-phase contract (SYNTHETIC-DATA integration test; NOT a
real-market validation). Uses the REAL objects each phase produces: Phase 5 `Opportunity` and
`RiskScore`, Phase 6 `backtest_record`, Phase 7 `BacktestResult` - read by pqp.portfolio through
its adapters (no stand-ins)."""

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from pqp.backtest.costs import CostModel
from pqp.backtest.engine import run_backtest
from pqp.core.enums import Interval
from pqp.intelligence.opportunity import Opportunity, OpportunityType, detect
from pqp.intelligence.regime import analyse
from pqp.intelligence.risk import RiskAction, RiskLevel, RiskScore, market_risk, portfolio_risk
from pqp.portfolio.adapters import (
    from_phase5_opportunity,
    from_phase5_risk,
    from_phase6_record,
    from_phase7_result,
)
from pqp.portfolio.assessment import Thresholds, assess
from pqp.portfolio.report import build_portfolio_report, report_to_json
from pqp.portfolio.risk import equity_curve_risk
from pqp.portfolio.sizing import SizingRequest, suggest
from pqp.portfolio.types import Status, Trust
from pqp.valuation.report import backtest_record, build_report
from tests.unit.factors.synthetic import AS_OF as P5_AS_OF  # Phase 5 fixtures' decision time
from tests.unit.factors.synthetic import after_close
from tests.unit.phase5.market_synthetic import build
from tests.unit.phase5.test_opportunity import CTX, dual, mtf, pat
from tests.unit.phase6.fixtures import AS_OF as P6_AS_OF
from tests.unit.phase6.fixtures import HIGH_GROWTH, NORMAL, scenarios
from tests.unit.phase7.fixtures import cfg, momentum_spec, sessions, world
from tests.unit.phase8.fixtures import portfolio

SIZE = suggest(SizingRequest("ZZSYN", 100.0, 100_000.0, 50_000.0, atr_value=2.0,
                             asset_volatility=0.3, adv_shares=1e5))  # fmt: skip


def real_opportunity(momentum: float | None = 70.0, safety: float | None = 65.0,
                     complete: bool = True, entry: bool = True) -> Opportunity:  # fmt: skip
    """A real Phase 5 Opportunity. complete=True also supplies the weekly pattern and a real
    regime report, so Phase 5's own completeness (>= 60%) allows an UNVERIFIED_SIGNAL status."""
    if not complete:
        return detect("ZZSYN", P5_AS_OF, dual(momentum=momentum, safety=safety),
                      mtf(pat(squeeze=True)), CTX)[0]  # fmt: skip
    mk = build("BULL")
    regime = analyse(replace(mk.inp, as_of=after_close(mk.days[-1])))
    # an ENTRY-type opportunity (RR-01: *_WATCH types and exit warnings never become candidates)
    found = detect("ZZSYN", P5_AS_OF, dual(momentum=momentum, safety=safety),
                   mtf(pat(breakout="BREAKOUT", breakout_level=99.0) if entry
                       else pat(squeeze=True), pat(Interval.W1)), CTX,
                   regime=regime)  # fmt: skip
    return (
        found[0]
        if not entry
        else next(o for o in found if o.type is OpportunityType.TREND_BREAKOUT)
    )


def test_phase5_insufficient_signal_status_is_refused_by_phase8() -> None:
    o = real_opportunity(complete=False)
    assert o.status.value == "INSUFFICIENT_DATA"  # Phase 5's own completeness 50% < 60%
    s = from_phase5_opportunity(o)
    assert not s.usable and "signal status INSUFFICIENT_DATA" in s.problems
    a = assess("ZZSYN", P5_AS_OF, s, None, None, sizing=SIZE)
    assert a.category == "INSUFFICIENT_DATA" and a.entry_plan == ()


def real_market_risk(scenario: str = "BULL", day: int = -1) -> RiskScore:
    mk = build(scenario)
    return market_risk(analyse(replace(mk.inp, as_of=after_close(mk.days[day]))))


# ---- Phase 5 -> Phase 8 ----------------------------------------------------------------------


def as_stock(score: RiskScore, symbol: str = "ZZSYN") -> RiskScore:
    """A real Phase 5 RiskScore re-scoped to STOCK (same type, same fields) for the stock slot."""
    return replace(score, scope="STOCK", subject=symbol)


def test_real_phase5_objects_map_with_values_times_and_status() -> None:
    o = real_opportunity()
    s = from_phase5_opportunity(o)
    assert s.momentum_score == o.momentum_score == 70.0
    assert s.generated_at == o.generated_at and s.signal_status == o.status.value
    assert s.risk_evidence == o.risk_evidence and s.usable
    r = from_phase5_risk(real_market_risk())
    assert r.level is not None and r.level == real_market_risk().level
    assert r.scope == "MARKET" and r.usable


def test_phase5_insufficient_risk_is_never_r0_in_phase8() -> None:
    mk = build("BULL")
    short = market_risk(analyse(replace(mk.inp, as_of=after_close(mk.days[30]))))
    assert short.level is None and short.status == "INSUFFICIENT_DATA"
    rv = from_phase5_risk(short)
    assert rv.level is None and not rv.usable
    stock = from_phase5_risk(as_stock(short))
    a = assess("ZZSYN", P5_AS_OF, from_phase5_opportunity(real_opportunity()), stock, rv,
               sizing=SIZE)  # fmt: skip
    assert a.category == "INSUFFICIENT_DATA" and a.entry_plan == ()


def test_phase5_high_market_risk_blocks_candidate() -> None:
    bear = real_market_risk("BEAR")  # the BEAR scenario ends at R3 / R4
    assert bear.level is not None and bear.level >= RiskLevel.R3
    as_of = bear.as_of + timedelta(hours=1)  # a current (not stale) reading
    sig = replace(from_phase5_opportunity(real_opportunity()), generated_at=as_of,
                  expires_at=as_of + timedelta(days=1))  # fmt: skip
    calm = from_phase5_risk(as_stock(replace(bear, level=RiskLevel.R0)))
    a = assess("ZZSYN", as_of, sig, calm, from_phase5_risk(bear), sizing=SIZE)
    expected = "AVOID" if bear.level >= RiskLevel.R4 else "WATCH"
    assert a.category == expected and a.entry_plan == ()
    stale = assess("ZZSYN", as_of + timedelta(days=400), sig, calm, from_phase5_risk(bear))
    assert stale.category == "INSUFFICIENT_DATA"  # R8-04: a 400-day-old reading is not current


def test_phase5_missing_scores_stay_missing() -> None:
    s = from_phase5_opportunity(real_opportunity(momentum=None, entry=False))
    assert not s.usable and s.momentum_score is None
    a = assess("ZZSYN", P5_AS_OF, s, None, None)
    assert a.category == "INSUFFICIENT_DATA"


def test_phase5_portfolio_risk_stub_is_superseded_not_modified() -> None:
    """E-06: Phase 5 still reports portfolio risk as DEFERRED (Phase 5 code unchanged); the
    Phase 8 report now provides the portfolio risk level."""
    stub = portfolio_risk(P5_AS_OF)
    assert stub.status == "DEFERRED" and stub.level is None
    r = build_portfolio_report(portfolio())
    assert r.portfolio_risk_level.startswith("R") and r.limits.coverage > 0.5


def test_rr_01_real_watch_and_exit_opportunities_never_become_candidates() -> None:
    mk = build("BULL")
    regime = analyse(replace(mk.inp, as_of=after_close(mk.days[-1])))
    calm = RiskScore("STOCK", "ZZSYN", P5_AS_OF, 10.0, 10.0, 1.0, RiskLevel.R1, "OK",
                     (), (), (), (), ())  # fmt: skip
    mkt = from_phase5_risk(replace(calm, scope="MARKET", subject="US_EQUITY"))
    squeeze = detect("ZZSYN", P5_AS_OF, dual(momentum=70.0, safety=65.0),
                     mtf(pat(squeeze=True), pat(Interval.W1)), CTX, regime=regime)  # fmt: skip
    exits = detect("ZZSYN", P5_AS_OF, dual(momentum=70.0, safety=65.0),
                   mtf(pat(squeeze=True), pat(Interval.W1)), CTX, regime=regime,
                   stock=(calm, RiskAction.EXIT_THESIS_INVALIDATED))  # fmt: skip
    seen = set()
    for o in (*squeeze, *exits):
        seen.add(o.type)
        a = assess("ZZSYN", P5_AS_OF + timedelta(minutes=1), from_phase5_opportunity(o),
                   from_phase5_risk(calm), mkt, sizing=SIZE)  # fmt: skip
        assert a.category != "CANDIDATE" and a.entry_plan == (), o.type
        if o.type is OpportunityType.EXIT_RISK_WARNING:
            assert a.category == "AVOID"
    assert {OpportunityType.VOLATILITY_SQUEEZE_WATCH, OpportunityType.EXIT_RISK_WARNING} <= seen


# ---- Phase 6 -> Phase 8 ----------------------------------------------------------------------


def test_phase6_valuation_enters_only_as_unverified_and_disabled() -> None:
    rec = backtest_record(build_report(replace(HIGH_GROWTH, price=900.0, symbol="ZZSYN").view(),
                                       *scenarios()))  # fmt: skip
    v = from_phase6_record(rec)
    assert v.trust is Trust.UNVERIFIED and v.usable and v.valuation_status != "UNDERVALUED"
    as_of = P6_AS_OF + timedelta(hours=1)
    sig = replace(from_phase5_opportunity(real_opportunity()), generated_at=as_of,
                  expires_at=as_of + timedelta(days=1))  # fmt: skip
    mkt = replace(real_market_risk(), as_of=as_of)
    risk, stock = from_phase5_risk(mkt), from_phase5_risk(as_stock(mkt))
    off = assess("ZZSYN", as_of, sig, stock, risk, v, SIZE)
    assert off.category == "CANDIDATE"
    assert any(f.startswith("VALUATION_UNVERIFIED_DISABLED") for f in off.flags)
    on = assess("ZZSYN", as_of, sig, stock, risk, v, SIZE,
                Thresholds(allow_unverified_valuation=True))  # fmt: skip
    assert on.category == "WATCH" and any(f.startswith("UNVERIFIED_INPUTS") for f in on.flags)


def test_phase6_insufficient_or_incomplete_records_are_unusable() -> None:
    from tests.unit.phase6.fixtures import LOSS_MAKING

    rec = backtest_record(build_report(LOSS_MAKING.view(), *scenarios(base_margin=0.05)))
    assert not from_phase6_record(rec).usable
    rec2 = backtest_record(build_report(NORMAL.view(), *scenarios())) | {"pit_status": "INCOMPLETE"}
    assert not from_phase6_record(rec2).usable
    rec3 = backtest_record(build_report(NORMAL.view(), *scenarios())) | {
        "valuation_score": math.nan
    }
    assert not from_phase6_record(rec3).usable


# ---- Phase 7 -> Phase 8 ----------------------------------------------------------------------


def test_phase7_backtest_equity_feeds_the_risk_engine() -> None:
    days = sessions()
    res = run_backtest(momentum_spec(), world(n=4), CostModel(), cfg(days[0], days[300]))
    c = from_phase7_result(res)
    assert c.usable and c.equity == res.equity and c.sessions == res.sessions
    risk = equity_curve_risk(c.equity)
    assert risk.status is Status.OK and risk.max_drawdown is not None
    assert res.metrics is not None and res.metrics.max_drawdown == pytest.approx(risk.max_drawdown)
    assert res.metrics.volatility == pytest.approx(risk.volatility)


def test_rr_02_real_backtest_with_an_unapplied_corporate_action_is_refused() -> None:
    from pqp.backtest.data import CorporateAction, Dataset

    days = sessions()
    base = world(n=2)
    held = base.instruments[0].instrument_id
    act = CorporateAction(held, days[50], "SPLIT", 0.5, None)  # known_at missing -> not applied
    d = Dataset(base.calendar_code, base.bars, base.instruments, base.universe, base.signals,
                [act])  # fmt: skip
    res = run_backtest(momentum_spec(), d, CostModel(), cfg(days[0], days[100]))
    assert res.status.value == "PARTIAL"  # RR-10: Phase 7 itself no longer reports plain OK
    assert any(w.startswith("CORPORATE_ACTION_NOT_APPLIED") for w in res.warnings)
    c = from_phase7_result(res)
    assert not c.usable and c.equity == ()


def test_phase7_result_on_unverified_inputs_or_invalid_is_not_used() -> None:
    from pqp.backtest.engine import BacktestConfig
    from pqp.backtest.strategy import Rule, StrategySpec

    days = sessions()
    res = run_backtest(momentum_spec(), world(n=2), CostModel(), cfg(days[0], days[100]))
    tainted = replace(res, unverified_inputs_used=True)
    assert not from_phase7_result(tainted).usable
    bad = run_backtest(StrategySpec("Z", "1", (Rule("momentum", ">", 0.0),), None, 1, 1),
                       world(n=2), CostModel(), BacktestConfig(days[10], days[0]))  # fmt: skip
    assert bad.status.value == "INVALID_INPUT" and not from_phase7_result(bad).usable


# ---- end to end ------------------------------------------------------------------------------


def test_synthetic_e2e_portfolio_report_with_phase5_assessment() -> None:
    a = assess("ZZSYN", P5_AS_OF, from_phase5_opportunity(real_opportunity()),
               from_phase5_risk(as_stock(replace(real_market_risk(),
                                                 as_of=P5_AS_OF - timedelta(hours=1)))),
               from_phase5_risk(replace(real_market_risk(), as_of=P5_AS_OF - timedelta(hours=1))),
               sizing=SIZE)  # fmt: skip
    rep = build_portfolio_report(portfolio(), optimization="MIN_VARIANCE", max_weight=0.6,
                                 assessments=(a,))  # fmt: skip
    text = report_to_json(rep)
    assert rep.status in (Status.OK, Status.PARTIAL) and "NaN" not in text
    assert rep.assessments[0].category in ("CANDIDATE", "WATCH")
    assert datetime.now(UTC) > P5_AS_OF  # synthetic past decision time
