"""Phase 5 addendum: market / stock risk scores, levels, review status and alert updates.

SYNTHETIC TEST DATA only. Research prompts, not orders: nothing here sizes a position or
places a stop.
"""

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta

import pytest

from pqp.core.enums import Interval
from pqp.intelligence import risk
from pqp.intelligence.mtf import analyse as mtf_analyse
from pqp.intelligence.regime import MarketInput, analyse
from pqp.intelligence.risk import (
    InvalidationRule,
    RiskAction,
    RiskAlertBook,
    RiskLevel,
    StockEvent,
    Thesis,
    market_risk,
    portfolio_risk,
    stock_risk,
)
from pqp.intelligence.types import NO_EXECUTION
from tests.unit.phase5.market_synthetic import build, close_of
from tests.unit.phase5.series_helpers import AS_OF, daily, weekly, zigzag

T0 = datetime(2026, 11, 13, 22, 0, tzinfo=UTC)


def mrisk(scenario: str, seed: int = 7) -> risk.RiskScore:
    return market_risk(analyse(build(scenario, seed).inp))


# ---- market ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ant,conf,extreme,level",
    [(0, 0, False, RiskLevel.R0), (34.9, 24.9, False, RiskLevel.R0),
     (35, 0, False, RiskLevel.R1), (0, 25, False, RiskLevel.R1),
     (60, 0, False, RiskLevel.R2), (0, 40, False, RiskLevel.R2),
     (0, 60, False, RiskLevel.R3), (0, 80, False, RiskLevel.R3),
     (0, 75, True, RiskLevel.R4), (100, 74.9, True, RiskLevel.R3)],
)  # fmt: skip
def test_level_thresholds(ant: float, conf: float, extreme: bool, level: RiskLevel) -> None:
    assert risk._level(ant, conf, extreme) is level


def test_anticipation_alone_never_exceeds_r2() -> None:
    assert risk._level(100, 0, True) is RiskLevel.R2


def test_market_risk_orders_scenarios() -> None:
    bull, rng, bear = mrisk("BULL"), mrisk("RANGE"), mrisk("BEAR")
    assert bull.level is RiskLevel.R0 and bear.level is not None and bear.level >= RiskLevel.R3
    assert bull.confirmation is not None and bear.confirmation is not None
    assert bull.confirmation < bear.confirmation
    assert rng.level is not None and rng.level <= RiskLevel.R2


@pytest.mark.parametrize("seed", range(1, 7))
def test_market_risk_stable_across_seeds(seed: int) -> None:
    assert mrisk("BULL", seed).level is RiskLevel.R0
    lv = mrisk("BEAR", seed).level
    assert lv is not None and lv >= RiskLevel.R3


def test_single_extreme_indicator_raises_watch_only() -> None:
    hv = mrisk("HIGH_VOL", 1)
    assert hv.level is not None and hv.level >= RiskLevel.R1
    comps = [risk.RiskComponent("x", "ANTICIPATION", 1.0, 1.0, "e"),
             *(risk.RiskComponent(f"a{i}", "ANTICIPATION", 0.0, 1.0, "e") for i in range(9)),
             risk.RiskComponent("c", "CONFIRMATION", 0.0, 1.0, "e")]  # fmt: skip
    s = risk._build("MARKET", "X", T0, comps, False, [], [])
    assert s.level is RiskLevel.R1


def test_anticipation_rises_before_confirmation_in_deterioration() -> None:
    m = build("CRASH_REPLAY")
    start = next(i for i, k in enumerate(m.phase_of_day) if k == 4)  # first crash day
    s = market_risk(analyse(replace(m.inp, as_of=close_of(m.days[start - 1]))))
    assert s.anticipation is not None and s.confirmation is not None
    assert s.anticipation >= 60 > s.confirmation
    assert s.level is RiskLevel.R2  # warning from anticipation, not yet confirmed


def test_insufficient_data_is_never_r0() -> None:
    m = build("BULL").inp
    s = market_risk(analyse(MarketInput(m.as_of, {})))
    assert s.level is None and s.status == "INSUFFICIENT_DATA"


def test_market_score_lists_evidence_and_conditions() -> None:
    s = mrisk("BEAR")
    assert s.risk_evidence and s.escalation_conditions and s.resolution_conditions
    assert s.calibration == "UNVALIDATED" and s.note == NO_EXECUTION
    assert {c.kind for c in s.components} == {"ANTICIPATION", "CONFIRMATION"}


def test_portfolio_risk_is_deferred() -> None:
    p = portfolio_risk(T0)
    assert p.status == "DEFERRED" and p.level is None and p.components == ()


# ---- stock -----------------------------------------------------------------------------------


def stock(closes: list[float]) -> tuple[risk.RiskScore, RiskAction, tuple[str, ...]]:
    d = daily(closes)
    mtf = mtf_analyse({Interval.D1: d, Interval.W1: weekly(d)}, AS_OF)
    return stock_risk("ZZSYN", AS_OF, mtf, d)


def test_healthy_uptrend_has_low_stock_risk() -> None:
    s, action, _ = stock(zigzag(700, 100, 0.0015))
    assert s.level is not None and s.level <= RiskLevel.R1
    assert action in (RiskAction.NONE, RiskAction.WATCH)


def test_downtrend_is_confirmed_stock_risk() -> None:
    s, action, _ = stock(zigzag(450, 100, 0.0015) + zigzag(250, 190, -0.003))
    assert s.level is not None and s.level >= RiskLevel.R3
    assert action is RiskAction.REDUCE_RISK_REVIEW
    names = {c.name for c in s.components if c.risk and c.risk >= 0.5}
    assert {"daily_downtrend", "weekly_downtrend", "drawdown"} <= names


def test_stock_without_data_is_watch_not_clear() -> None:
    mtf = mtf_analyse({}, AS_OF)
    s, action, _ = stock_risk("ZZSYN", AS_OF, mtf, None)
    assert s.level is None and action is RiskAction.WATCH


def test_thesis_invalidation_overrides_level() -> None:
    closes = zigzag(700, 100, 0.0015)
    d = daily(closes)
    mtf = mtf_analyse({Interval.D1: d}, AS_OF)
    thesis = Thesis(
        "ZZSYN",
        T0 - timedelta(days=30),
        "breakout continuation",
        (InvalidationRule("CLOSE_BELOW", closes[-1] * 1.01, "lost the level"),),
    )
    _, action, reasons = stock_risk("ZZSYN", AS_OF, mtf, d, thesis=thesis)
    assert action is RiskAction.EXIT_THESIS_INVALIDATED and reasons


def test_evidence_types_weighted_differently() -> None:
    closes = zigzag(700, 100, 0.0015)
    d = daily(closes)
    mtf = mtf_analyse({Interval.D1: d}, AS_OF)
    media = StockEvent("BEARISH", 1.0, "MEDIA_REPORT", "rumour")
    fact = StockEvent("BEARISH", 1.0, "CONFIRMED_FACT", "filing")
    sm, _, _ = stock_risk("ZZSYN", AS_OF, mtf, d, events=[media])
    sf, _, _ = stock_risk("ZZSYN", AS_OF, mtf, d, events=[fact])
    comp = {c.name: c.risk for c in sm.components}
    assert comp["unconfirmed_bearish_events"] == pytest.approx(risk.EVIDENCE_WEIGHT["MEDIA_REPORT"])
    assert comp["confirmed_bearish_fact"] == 0.0
    assert {c.name: c.risk for c in sf.components}["confirmed_bearish_fact"] == 1.0
    assert sf.confirmation is not None and sm.confirmation is not None
    assert sf.confirmation > sm.confirmation


def test_stock_risk_does_not_take_market_input() -> None:
    import inspect

    params = set(inspect.signature(stock_risk).parameters)
    assert not params & {"regime", "market", "market_risk"}


# ---- alerts ----------------------------------------------------------------------------------


def score(level: RiskLevel | None, subject: str = "ZZSYN") -> risk.RiskScore:
    base = risk.portfolio_risk(T0)
    return replace(base, scope="STOCK", subject=subject, level=level, status="OK",
                   risk_evidence=(f"ev-{level}",), anticipation=50.0, confirmation=30.0,
                   coverage=0.9)  # fmt: skip


def test_alert_lifecycle_updates_one_record() -> None:
    book = RiskAlertBook()
    assert book.update(score(RiskLevel.R0), T0) is None
    assert book.update(score(None), T0) is None
    a = book.update(score(RiskLevel.R1), T0, news_sources=["wire-a"])
    assert a is not None and a.change == "NEW" and a.revision == 1
    b = book.update(score(RiskLevel.R1), T0 + timedelta(hours=1), news_sources=["wire-b"])
    assert b is not None and b.change == "UPDATED" and b.alert_id == a.alert_id
    assert b.news_sources == ("wire-a", "wire-b")
    c = book.update(
        score(RiskLevel.R3), T0 + timedelta(hours=2), action=RiskAction.REDUCE_RISK_REVIEW
    )
    assert c is not None and c.change == "ESCALATED" and c.previous_level is RiskLevel.R1
    d = book.update(score(RiskLevel.R2), T0 + timedelta(hours=3))
    assert d is not None and d.change == "DEESCALATED"
    e = book.update(score(RiskLevel.R0), T0 + timedelta(hours=4))
    assert e is not None and e.change == "DEESCALATED"
    f = book.update(score(RiskLevel.R0), T0 + timedelta(hours=5))
    assert f is not None and f.change == "RESOLVED" and f.revision == 6
    assert len(book.alerts) == 1
    assert [h[1] for h in f.history] == ["NEW", "UPDATED", "ESCALATED", "DEESCALATED",
                                         "DEESCALATED", "RESOLVED"]  # fmt: skip
    g = book.update(score(RiskLevel.R2), T0 + timedelta(days=1))
    assert g is not None and g.change == "NEW" and g.alert_id != a.alert_id


def test_alerts_are_per_subject() -> None:
    book = RiskAlertBook()
    book.update(score(RiskLevel.R2, "AAA"), T0)
    book.update(score(RiskLevel.R2, "BBB"), T0)
    book.update(score(RiskLevel.R2, "AAA"), T0 + timedelta(minutes=5))
    assert len(book.alerts) == 2


def test_alert_carries_all_notification_fields() -> None:
    required = {
        "alert_id",
        "first_detected_at",
        "risk_time",
        "updated_at",
        "revision",
        "level",
        "previous_level",
        "change",
        "action",
        "anticipation",
        "confirmation",
        "market_level",
        "stock_level",
        "evidence",
        "counter_evidence",
        "news_sources",
        "impact_paths",
        "price_reaction",
        "escalation_conditions",
        "resolution_conditions",
        "review_items",
        "confidence",
        "history",
        "note",
    }
    assert required <= {f.name for f in fields(risk.RiskAlert)}
    a = RiskAlertBook().update(score(RiskLevel.R2), T0, market_level=RiskLevel.R1)
    assert a is not None and a.note == NO_EXECUTION and a.market_level is RiskLevel.R1


def test_review_statuses_are_research_actions_only() -> None:
    assert {a.value for a in RiskAction} == {"NONE", "WATCH", "CAUTION", "REDUCE_RISK_REVIEW",
                                            "EXIT_THESIS_INVALIDATED"}  # fmt: skip


def test_market_risk_uses_the_configured_benchmark() -> None:
    inp = build("BULL").inp
    r = analyse(replace(inp, benchmark="DJI"))
    assert r.benchmark == "DJI"
    s = market_risk(r)
    dd = next(c for c in s.components if c.name == "drawdown")
    assert r.value("DJI.drawdown_252") is not None and dd.risk is not None
    assert s.level is not None
