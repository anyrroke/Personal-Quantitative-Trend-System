"""WP8-7 adapters, WP8-8 assessment, WP8-9 report (SYNTHETIC TEST DATA; plain stand-in objects
here - the real Phase 5 / 6 / 7 objects are exercised in tests/integration/phase8_cross_phase)."""

import json
import math
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from pqp.portfolio.adapters import (
    from_phase5_opportunity,
    from_phase5_risk,
    from_phase6_record,
    from_phase7_result,
)
from pqp.portfolio.assessment import Thresholds, assess
from pqp.portfolio.report import build_portfolio_report, input_fingerprint, report_to_json
from pqp.portfolio.sizing import SizingRequest, suggest
from pqp.portfolio.types import Status, Trust
from tests.unit.phase8.fixtures import AS_OF, portfolio


def opp(**kw: Any) -> SimpleNamespace:
    base = {"symbol": "ZZA", "type": SimpleNamespace(value="TREND_BREAKOUT"),
            "generated_at": AS_OF - timedelta(hours=1),
            "expires_at": AS_OF + timedelta(days=5), "momentum_score": 70.0,
            "entry_safety_score": 65.0, "status": SimpleNamespace(value="UNVERIFIED_SIGNAL"),
            "market_risk": "R1", "risk_evidence": ("valuation data MISSING",),
            "invalidation": (SimpleNamespace(description="close below 95"),)}  # fmt: skip
    return SimpleNamespace(**(base | kw))


def mrisk(level: Any = 1, **kw: Any) -> SimpleNamespace:
    """Phase 5 market-risk shape: scope MARKET, subject US_EQUITY."""
    return risk(level, **({"scope": "MARKET", "subject": "US_EQUITY"} | kw))


def risk(level: Any = 1, **kw: Any) -> SimpleNamespace:
    base = {"scope": "STOCK", "subject": "ZZA", "as_of": AS_OF - timedelta(hours=2),
            "level": level, "status": "OK", "risk_evidence": ()}  # fmt: skip
    return SimpleNamespace(**(base | kw))


def record(**kw: Any) -> dict[str, object]:
    return {"symbol": "ZZA", "as_of": (AS_OF - timedelta(days=1)).isoformat(), "status": "OK",
            "pit_status": "COMPLETE", "valuation_status": "OVERVALUED",
            "valuation_score": 20.0} | kw  # fmt: skip


SIZE = suggest(SizingRequest("ZZA", 100.0, 100_000.0, 50_000.0, atr_value=2.0,
                             asset_volatility=0.3, adv_shares=1e5))  # fmt: skip


# ---- WP8-7 adapters ----------------------------------------------------------------------------


def test_opportunity_adapter_keeps_values_and_reports_problems() -> None:
    s = from_phase5_opportunity(opp())
    assert s.usable and s.momentum_score == 70.0 and s.signal_status == "UNVERIFIED_SIGNAL"
    assert s.invalidation == ("close below 95",)
    for kw, needle in (
        ({"momentum_score": None}, "momentum_score missing"),
        ({"entry_safety_score": math.nan}, "not a finite number"),
        ({"status": SimpleNamespace(value="STALE_DATA")}, "STALE_DATA"),
        ({"generated_at": AS_OF.replace(tzinfo=None)}, "timezone-aware"),
    ):
        bad = from_phase5_opportunity(opp(**kw))
        assert not bad.usable and any(needle in p for p in bad.problems)


@pytest.mark.parametrize("level", [None, 7, True, "R1", math.nan])
def test_risk_adapter_never_turns_missing_into_r0(level: Any) -> None:
    r = from_phase5_risk(risk(level))
    assert r.level is None and not r.usable
    assert from_phase5_risk(risk(3)).level == 3


def test_valuation_adapter_is_always_unverified() -> None:
    v = from_phase6_record(record())
    assert v.usable and v.trust is Trust.UNVERIFIED and v.valuation_score == 20.0
    for kw in ({"status": "INSUFFICIENT_DATA"}, {"pit_status": "INCOMPLETE"},
               {"valuation_score": math.nan}, {"as_of": "2026-11-29T22:00:00"},
               {"as_of": "garbage"}):  # fmt: skip
        assert not from_phase6_record(record(**kw)).usable


def curve() -> SimpleNamespace:
    """Phase 7 BacktestResult shape."""
    return SimpleNamespace(
        status=SimpleNamespace(value="OK"),
        sessions=(date(2026, 1, 2), date(2026, 1, 5), date(2026, 1, 6)),
        equity=(100.0, 101.0, 99.0),
        warnings=(),
        unverified_inputs_used=False,
    )


def test_backtest_adapter() -> None:
    ok = curve()
    c = from_phase7_result(ok)
    assert c.usable and c.equity == (100.0, 101.0, 99.0)
    assert not from_phase7_result(replace_ns(ok, unverified_inputs_used=True)).usable
    assert from_phase7_result(replace_ns(ok, unverified_inputs_used=True), True).usable
    assert not from_phase7_result(replace_ns(ok, equity=(100.0, math.inf, 99.0))).usable
    assert not from_phase7_result(replace_ns(ok, status="INVALID_INPUT")).usable
    assert not from_phase7_result(replace_ns(ok, sessions=ok.sessions[:2])).usable
    # R8-08: non-date / unordered sessions and a missing unverified flag fail closed
    assert not from_phase7_result(replace_ns(ok, sessions=(1, 2, 3))).usable
    assert not from_phase7_result(replace_ns(ok, sessions=ok.sessions[::-1])).usable
    no_flag = SimpleNamespace(
        **{k: v for k, v in vars(ok).items() if k != "unverified_inputs_used"}
    )
    assert not from_phase7_result(no_flag).usable
    assert not from_phase7_result(no_flag, allow_unverified=True).usable  # missing != verified
    dup = (ok.sessions[0], ok.sessions[0], ok.sessions[2])
    assert not from_phase7_result(replace_ns(ok, sessions=dup)).usable


def replace_ns(ns: SimpleNamespace, **kw: Any) -> SimpleNamespace:
    return SimpleNamespace(**(vars(ns) | kw))


# ---- WP8-8 assessment --------------------------------------------------------------------------


def run(signal: Any = None, stock: Any = None, market: Any = None, **kw: Any):  # type: ignore[no-untyped-def]
    return assess(
        "ZZA",
        AS_OF,
        from_phase5_opportunity(signal or opp()),
        from_phase5_risk(stock or risk(1)),
        from_phase5_risk(market or mrisk(1)),
        **kw,
    )


def test_candidate_with_staged_entry_plan() -> None:
    a = run(sizing=SIZE)
    assert a.category == "CANDIDATE" and {g.result for g in a.gates} == {"PASS"}
    assert [t.shares for t in a.entry_plan] == [50, 25, 25] and a.stop == 96.0
    assert "risk evidence: valuation data MISSING" in a.counter_evidence
    assert "invalidation: close below 95" in a.counter_evidence
    assert run().entry_plan == () and "SIZE_NOT_AVAILABLE: no entry plan" in run().flags


@pytest.mark.parametrize(
    ("kw", "category"),
    [
        ({"signal": opp(momentum_score=40.0)}, "WATCH"),
        ({"signal": opp(entry_safety_score=10.0)}, "WATCH"),
        ({"stock": risk(3)}, "AVOID"),
        ({"market": mrisk(4)}, "AVOID"),
        ({"market": mrisk(3)}, "WATCH"),
        ({"signal": opp(momentum_score=None)}, "INSUFFICIENT_DATA"),
        ({"stock": risk(None)}, "INSUFFICIENT_DATA"),
        ({"signal": opp(generated_at=AS_OF + timedelta(minutes=1))}, "INSUFFICIENT_DATA"),
        ({"signal": opp(expires_at=AS_OF - timedelta(days=1))}, "INSUFFICIENT_DATA"),
        ({"market": mrisk(1, as_of=AS_OF + timedelta(hours=1))}, "INSUFFICIENT_DATA"),
        ({"market": mrisk(1, as_of=AS_OF - timedelta(days=30))}, "INSUFFICIENT_DATA"),  # R8-04
        ({"stock": risk(0, as_of=AS_OF - timedelta(days=365))}, "INSUFFICIENT_DATA"),
    ],
)
def test_gate_categories(kw: dict[str, Any], category: str) -> None:
    assert run(**kw).category == category


def test_scores_are_gates_not_an_average() -> None:
    """A very high momentum cannot compensate a failed entry-safety gate."""
    assert run(signal=opp(momentum_score=100.0, entry_safety_score=49.9)).category == "WATCH"


def test_valuation_disabled_by_default_and_only_blocks_when_enabled() -> None:
    v = from_phase6_record(record())
    off = run(valuation=v, sizing=SIZE)
    assert off.category == "CANDIDATE"
    assert any(f.startswith("VALUATION_UNVERIFIED_DISABLED") for f in off.flags)
    on = run(valuation=v, sizing=SIZE, thresholds=Thresholds(allow_unverified_valuation=True))
    assert on.category == "WATCH" and any("OVERVALUED" in c for c in on.counter_evidence)
    assert any(f.startswith("UNVERIFIED_INPUTS") for f in on.flags)
    cheap = from_phase6_record(record(valuation_status="UNDERVALUED", valuation_score=90.0))
    weak = run(signal=opp(momentum_score=40.0), valuation=cheap,
               thresholds=Thresholds(allow_unverified_valuation=True))  # fmt: skip
    assert weak.category == "WATCH"  # undervalued never upgrades
    future = from_phase6_record(record(as_of=(AS_OF + timedelta(days=1)).isoformat()))
    f = run(valuation=future, thresholds=Thresholds(allow_unverified_valuation=True))
    assert any(x.startswith("VALUATION_UNUSABLE") for x in f.flags)


def test_invalid_assessment_inputs() -> None:
    a = assess("ZZA", AS_OF.replace(tzinfo=None), None, None, None)
    assert a.category == "INVALID_INPUT"
    b = run(thresholds=Thresholds(max_stock_level=9))
    assert b.category == "INVALID_INPUT" and b.errors


# ---- WP8-9 report ------------------------------------------------------------------------------


def test_report_aggregates_and_serializes() -> None:
    r = build_portfolio_report(portfolio(), optimization="RISK_PARITY", max_weight=0.6,
                               assessments=(run(sizing=SIZE),))  # fmt: skip
    assert r.status is Status.OK and r.portfolio_risk_level == r.limits.level_name
    assert r.target_weights is not None and r.target_weights.status is Status.OK
    text = report_to_json(r)
    assert "NaN" not in text and "Infinity" not in text
    assert json.loads(text)["assessments"][0]["category"] == "CANDIDATE"
    assert r.input_fingerprint == input_fingerprint(portfolio())
    assert build_portfolio_report(portfolio()) == build_portfolio_report(portfolio())
    assert "nothing here places, cancels or changes orders" in r.note.lower()


def test_report_never_hides_a_bad_part() -> None:
    inp = portfolio(n_inst=2)
    mkt = dict(inp.market)
    del mkt[2]
    r = build_portfolio_report(replace(inp, market=mkt), optimization="MIN_VARIANCE")
    assert r.status is Status.INSUFFICIENT_DATA and r.target_weights is None
    assert any(f.startswith("OPTIMIZATION_NOT_RUN") for f in r.flags)
    inv = build_portfolio_report(replace(inp, cash=math.nan))
    assert inv.status is Status.INVALID_INPUT
    bad = build_portfolio_report(inp, assessments=(assess("Z", AS_OF.replace(tzinfo=None),
                                                          None, None, None),))  # fmt: skip
    assert bad.status is Status.INVALID_INPUT
    corrupted = replace(build_portfolio_report(inp), input_fingerprint=math.nan)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        report_to_json(corrupted)


def test_r8_05_inconsistent_inputs_are_invalid() -> None:
    sig = from_phase5_opportunity(opp())
    stock, market = from_phase5_risk(risk(1)), from_phase5_risk(mrisk(1))
    cases = [
        assess("OTHER", AS_OF, sig, from_phase5_risk(risk(1, subject="OTHER")), market),
        assess("ZZA", AS_OF, sig, from_phase5_risk(risk(1, subject="OTHER")), market),
        assess("ZZA", AS_OF, sig, stock, stock),  # a STOCK view passed as market risk
        assess("ZZA", AS_OF, sig, market, market),  # a MARKET view passed as stock risk
        assess("ZZA", AS_OF, sig, stock, market, sizing=replace(SIZE, symbol="ZZZ")),
        assess("ZZA", AS_OF, sig, stock, market, from_phase6_record(record(symbol="ZZB"))),
    ]
    for a in cases:
        assert a.category == "INVALID_INPUT" and a.errors and a.entry_plan == ()


def test_r8_03_signal_status_allowlist_and_unverified_flag() -> None:
    for st in ("INVALID_INPUT", "garbage", ""):
        assert not from_phase5_opportunity(opp(status=SimpleNamespace(value=st))).usable
    assert not from_phase5_opportunity(opp(expires_at=None)).usable  # R8-04
    a = run(sizing=SIZE)
    assert any(f.startswith("UNVERIFIED_SIGNAL") for f in a.flags)


@pytest.mark.parametrize(
    ("shares", "plan"), [(1, [1]), (3, [3]), (4, [2, 1, 1]), (101, [51, 25, 25])]
)
def test_r8_07_tranches_never_leave_the_first_one_empty(shares: int, plan: list[int]) -> None:
    a = run(sizing=replace(SIZE, shares=shares))
    assert [t.shares for t in a.entry_plan] == plan and a.entry_plan[0].shares > 0


def test_r8_09_unknown_valuation_status_is_unusable() -> None:
    assert not from_phase6_record(record(valuation_status="BOGUS")).usable
    assert not from_phase6_record(record(valuation_status="overvalued")).usable


@pytest.mark.parametrize(
    ("otype", "category"),
    [("TREND_BREAKOUT", "CANDIDATE"), ("TREND_PULLBACK", "CANDIDATE"),
     ("MOMENTUM_ACCELERATION", "CANDIDATE"), ("OVERSOLD_REBOUND_WATCH", "WATCH"),
     ("VOLATILITY_SQUEEZE_WATCH", "WATCH"), ("EXIT_RISK_WARNING", "AVOID")],
)  # fmt: skip
def test_rr_01_only_entry_types_become_candidates(otype: str, category: str) -> None:
    a = run(signal=opp(type=SimpleNamespace(value=otype)), sizing=SIZE)
    assert a.category == category
    assert (a.entry_plan != ()) is (category == "CANDIDATE")
    if otype == "EXIT_RISK_WARNING":
        assert any("EXIT_RISK_WARNING" in c for c in a.counter_evidence)


@pytest.mark.parametrize("otype", [None, "", "BUY_NOW"])
def test_rr_01_unknown_or_missing_type_fails_closed(otype: str | None) -> None:
    o = opp() if otype is None else opp(type=otype)
    if otype is None:
        del o.type
    s = from_phase5_opportunity(o)
    assert not s.usable and any("opportunity type" in p for p in s.problems)
    assert run(signal=o, sizing=SIZE).category == "INSUFFICIENT_DATA"


@pytest.mark.parametrize(
    "warning",
    ["CORPORATE_ACTION_NOT_APPLIED: 1 action(s) on held names",
     "PIT_INCOMPLETE: some signals were proven only by published_at",
     "PIT_INCOMPLETE_ACTIONS: 2 corporate actions"],
)  # fmt: skip
def test_rr_02_unreliable_backtest_curves_are_refused(warning: str) -> None:
    ok = curve()
    assert from_phase7_result(ok).usable
    bad = from_phase7_result(replace_ns(ok, warnings=(warning,)))
    assert not bad.usable and bad.equity == () and any("unreliable" in p for p in bad.problems)
    fine = from_phase7_result(replace_ns(ok, warnings=("OPEN_POSITIONS_AT_END: 1",)))
    assert fine.usable  # a disclosure that does not corrupt the curve
