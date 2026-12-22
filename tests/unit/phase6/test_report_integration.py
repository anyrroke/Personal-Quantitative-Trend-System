"""Phase 6 valuation report: four separate questions, reliability kept apart from value,
integration interfaces (SYNTHETIC TEST DATA only)."""

import inspect
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta

from pqp.valuation.report import (
    ValuationReport,
    backtest_record,
    build_report,
    model_agreement,
    to_opportunity_valuation,
)
from pqp.valuation.types import NO_ADVICE, PitStatus, Status, ValuationStatus
from tests.unit.phase6.fixtures import (
    AS_OF,
    FY,
    HIGH_GROWTH,
    LOSS_MAKING,
    NORMAL,
    Co,
    d,
    history,
    peers,
    scenarios,
)


def test_excellent_business_can_be_expensive() -> None:
    great = replace(HIGH_GROWTH, price=900.0)
    r = build_report(great.view(), *scenarios())
    assert r.fundamentals.score is not None and r.fundamentals.score >= 80
    assert r.valuation_status in (ValuationStatus.OVERVALUED, ValuationStatus.SEVERELY_OVERVALUED)
    assert "does NOT mean the stock is cheap" in r.fundamentals.note


def test_weak_business_can_be_cheap() -> None:
    weak = Co(revenue=(1000.0, 980.0, 960.0), op_margin=(0.06, 0.05, 0.05),
              ocf_pct=(0.06, 0.05, 0.05), price=3.0, price_1y_ago=4.0)  # fmt: skip
    r = build_report(weak.view(), *scenarios(base_growth=0.0, base_margin=0.06))
    assert r.valuation_status is ValuationStatus.UNDERVALUED
    assert r.fundamentals.score is not None and r.fundamentals.score < 50


def test_cheap_but_incomplete_data_has_low_reliability() -> None:
    co = replace(NORMAL, price=15.0)
    inp = co.input()
    periods = list(inp.periods)
    vals = {k: v for k, v in periods[2].values.items()
            if k not in ("depreciation_amortization", "net_income", "eps", "eps_diluted",
                         "free_cash_flow", "operating_cash_flow")}  # fmt: skip
    vals["cash"] = d(300.0, FY[2], known=False)  # published only: PIT incomplete
    periods[2] = replace(periods[2], values=vals)
    from pqp.valuation.contract import point_in_time

    v = point_in_time(replace(inp, periods=periods), AS_OF)
    r = build_report(v, *scenarios())
    full = build_report(co.view(), *scenarios())
    assert r.valuation_status is ValuationStatus.UNDERVALUED  # the value view is kept...
    assert full.valuation_status is ValuationStatus.UNDERVALUED
    # ...but its reliability is reported separately and is lower than with complete data
    assert r.data_completeness < 0.7 < full.data_completeness == 1.0
    assert r.valuation_quality != "HIGH" and full.valuation_quality == "HIGH"
    assert r.valuation_confidence <= full.valuation_confidence
    assert r.pit_status is PitStatus.INCOMPLETE and full.pit_status is PitStatus.COMPLETE
    assert set(r.missing_inputs) == {"net_income", "eps", "fcf", "depreciation_amortization"}


def test_missing_data_never_produces_a_verdict() -> None:
    v = NORMAL.view()
    thin = replace(v, current={k: x for k, x in v.current.items() if k != "revenue"})
    r = build_report(thin, *scenarios())
    assert r.valuation_status is ValuationStatus.INSUFFICIENT_DATA
    assert r.status is Status.INSUFFICIENT_DATA and r.valuation_score is None


def test_dcf_vs_relative_disagreement_is_kept() -> None:
    r = build_report(NORMAL.view(), *scenarios(), peers=peers(ev_ebitda=40.0, pe=70.0, ps=12.0))
    assert r.agreement.disagreement and any(f.startswith("MODEL_DISAGREEMENT") for f in r.flags)
    assert r.valuation_confidence < 0.5
    assert len(r.agreement.method_values) >= 3


def test_model_agreement_helper() -> None:
    assert model_agreement({"a": 10.0}, 9.0).agreement == 1.0
    a = model_agreement({"a": 10.0, "b": 30.0}, 20.0)
    assert a.disagreement and a.direction_conflict and a.dispersion is not None


def test_report_fields_separate_value_and_confidence() -> None:
    names = {f.name for f in fields(ValuationReport)}
    assert {"valuation_score", "valuation_confidence", "data_completeness", "agreement",
            "missing_inputs", "unvalidated_assumptions", "fundamentals", "bubble",
            "overvaluation_score"} <= names  # fmt: skip
    assert not {n for n in names if "momentum" in n or "entry_safety" in n or "order" in n}
    params = set(inspect.signature(build_report).parameters)
    assert not {p for p in params if "momentum" in p or "safety" in p}
    r = build_report(NORMAL.view(), *scenarios())
    assert r.note == NO_ADVICE and r.calibration == "UNVALIDATED"
    assert r.valuation_confidence <= 0.5


def test_loss_maker_report() -> None:
    r = build_report(LOSS_MAKING.view(), *scenarios(base_margin=0.05), peers=peers())
    assert r.relative.multiples["pe"].status is Status.NOT_APPLICABLE
    assert to_opportunity_valuation(LOSS_MAKING.view(), r) == {}


def test_opportunity_interface_matches_phase5_contract() -> None:
    from pqp.intelligence.opportunity import detect
    from tests.unit.phase5.test_opportunity import CTX, dual, mtf, pat

    co = replace(NORMAL, history=history("pe", [10.0 + 0.5 * i for i in range(30)]))
    v = co.view()
    r = build_report(v, *scenarios())
    val = to_opportunity_valuation(v, r)
    assert isinstance(val["pe"], float) and len(val["pe_history"]) == 30  # type: ignore[arg-type]
    opp = detect("ZZVAL", AS_OF, dual(), mtf(pat(squeeze=True)), CTX, valuation=val)[0]
    joined = " | ".join(opp.risk_evidence)
    assert "valuation data MISSING" not in joined
    assert opp.momentum_score == 70.0  # momentum untouched by valuation


def test_backtest_record_carries_pit_status() -> None:
    r = build_report(NORMAL.view(), *scenarios())
    rec = backtest_record(r)
    assert rec["pit_status"] == "COMPLETE" and "NOT_PERFORMED" in str(rec["real_pit_validation"])
    assert rec["version"] == "valuation-v1" and rec["calibration"] == "UNVALIDATED"
    assert rec["base"] == r.margin.base_value


def test_historical_report_uses_only_data_known_then() -> None:
    as_of = datetime(2025, 3, 1, 22, 0, tzinfo=UTC)
    co = NORMAL
    inp = co.input(as_of)  # market data stamped at that as_of
    from pqp.valuation.contract import point_in_time

    v = point_in_time(inp, as_of)
    r = build_report(v, *scenarios())
    assert v.current_period == "FY2024" and r.as_of == as_of.isoformat()
    later = point_in_time(co.input(AS_OF), as_of)  # today's prices are future at that as_of
    r2 = build_report(later, *scenarios())
    assert r2.valuation_status is ValuationStatus.INSUFFICIENT_DATA
    assert r2.margin.reason == "current price missing or invalid"


def test_deterministic_report() -> None:
    a = build_report(NORMAL.view(), *scenarios(), peers=peers())
    b = build_report(NORMAL.view(), *scenarios(), peers=peers())
    assert a == b


def test_stale_inputs_flagged_in_report() -> None:
    late = AS_OF + timedelta(days=400)
    from pqp.valuation.contract import point_in_time

    v = point_in_time(NORMAL.input(AS_OF), late)
    r = build_report(v, *scenarios())
    assert "STALE_FINANCIALS" in r.flags and "STALE_PRICE" in r.flags
