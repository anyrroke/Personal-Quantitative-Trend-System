"""Phase 5 addendum: point-in-time replay validation of risk warnings.

Runs on a SYNTHETIC stylized crash scenario. This checks the harness and the rule behaviour
on designed data; it is NOT a historical validation (real-history replay is BLOCKED until an
approved historical source exists) and says nothing about real-market precision.
"""

from dataclasses import replace
from datetime import datetime
from functools import cache

import pytest

from pqp.intelligence.regime import MarketInput
from pqp.intelligence.replay import (
    DISCLAIMER,
    SIGNALS,
    ReplayResult,
    label_drawdowns,
    market_evaluator,
    replay,
    truncate,
)
from pqp.intelligence.risk import RiskLevel
from tests.unit.phase5.market_synthetic import Market, build, close_of
from tests.unit.phase5.series_helpers import daily, with_future


@cache
def market() -> Market:
    return build("CRASH_REPLAY")


@cache
def result() -> ReplayResult:
    m = market()
    dates = [close_of(d) for d in m.days[260::3]]
    return replay(market_evaluator(m.inp), dates, label_drawdowns(m.inp.indices["SPX"]))


def test_one_designed_event_is_labelled() -> None:
    events = result().events
    assert len(events) == 1
    e = events[0]
    assert e.depth <= -0.2 and e.peak < e.onset <= e.trough
    assert e.peak >= market().days[market().phase_of_day.index(3)]  # peak after the false alarm


def test_multi_factor_detects_with_lead_time() -> None:
    m = result().metrics["multi_factor_level"]
    assert m.detected == 1 and m.miss_rate == 0.0
    assert m.lead_days[0] is not None and m.lead_days[0] > 0


def test_anticipation_leads_confirmation() -> None:
    a, c = result().metrics["anticipation"], result().metrics["confirmation"]
    assert a.lead_days[0] is not None and c.lead_days[0] is not None
    assert a.lead_days[0] > c.lead_days[0]


def test_single_indicators_compared_with_multi_factor() -> None:
    metrics = result().metrics
    assert {k for k in metrics if k.startswith("single:")} >= {
        "single:vix_level",
        "single:breadth_divergence",
    }
    multi = metrics["multi_factor_level"]
    singles = [m for k, m in metrics.items() if k.startswith("single:")]
    # at least one single indicator raises false positives that the multi-factor level avoids
    assert multi.precision is not None
    assert any(s.false_positives > multi.false_positives for s in singles)


def test_metrics_are_well_formed() -> None:
    for m in result().metrics.values():
        assert m.true_positives + m.false_positives == m.episodes
        assert m.events == 1 and m.detected + round((m.miss_rate or 0) * m.events) == m.events
        assert 0 <= m.alert_day_share <= 1
        if m.episodes:
            assert m.precision is not None and m.false_positive_share is not None
            assert abs(m.precision + m.false_positive_share - 1) < 1e-9


def test_escalation_speed_reported() -> None:
    esc = result().escalation_days
    assert len(esc) == 1 and esc[0] is not None and esc[0] > 0


def test_no_lookahead_future_poison_changes_nothing() -> None:
    m = market()
    as_of = close_of(market().days[market().phase_of_day.index(4) - 1])  # session before crash
    poisoned = replace(
        m.inp,
        indices={k: with_future(v, as_of, 0.3) for k, v in m.inp.indices.items()},
        vix=with_future(m.inp.vix, as_of, 4.0) if m.inp.vix else None,
        members=[with_future(s, as_of, 0.3) for s in m.inp.members],
        leaders=[with_future(s, as_of, 0.3) for s in m.inp.leaders],
        sectors={k: with_future(v, as_of, 0.3) for k, v in m.inp.sectors.items()},
        rates={k: [(d, x * (9 if d > as_of.date() else 1)) for d, x in v]
               for k, v in m.inp.rates.items()},
    )  # fmt: skip
    assert market_evaluator(m.inp)(as_of) == market_evaluator(poisoned)(as_of)


def test_truncate_drops_everything_after_as_of() -> None:
    m = market()
    as_of = close_of(m.days[400])
    t = truncate(m.inp, as_of)
    assert t.as_of == as_of
    for s in [*t.indices.values(), *t.members, *t.leaders, *t.sectors.values()]:
        assert max(b.ts for b in s.bars) <= as_of
    assert all(d <= as_of.date() for v in t.rates.values() for d, _ in v)


def test_dates_must_be_chronological() -> None:
    m = market()
    d = [close_of(m.days[300]), close_of(m.days[299])]
    with pytest.raises(ValueError, match="chronological"):
        replay(market_evaluator(m.inp), d, [])


def test_insufficient_data_dates_are_counted_not_assumed_normal() -> None:
    m = market()
    empty = MarketInput(m.inp.as_of, {})
    r = replay(market_evaluator(empty), [close_of(m.days[-1])], [])
    assert r.insufficient_dates == 1
    assert r.metrics["multi_factor_level"].episodes == 0


def test_label_drawdowns_simple_path() -> None:
    closes = [100.0] * 30 + [100 - i for i in range(1, 16)] + [86 + i for i in range(20)]
    events = label_drawdowns(daily(closes))
    assert len(events) == 1 and events[0].depth == pytest.approx(-0.15)
    assert label_drawdowns(daily([100.0 + i for i in range(60)])) == []


def test_disclaimer_never_claims_certainty() -> None:
    assert "not a forecast" in DISCLAIMER and "No claim" in DISCLAIMER
    assert result().disclaimer == DISCLAIMER


def test_default_signals_cover_required_comparisons() -> None:
    assert {"anticipation", "confirmation", "multi_factor_level"} <= set(SIGNALS)


def test_crash_reaches_high_levels() -> None:
    m = market()
    as_of = close_of(m.days[m.phase_of_day.index(5) - 1])  # last crash day
    s = market_evaluator(m.inp)(as_of)
    assert s.level is not None and s.level >= RiskLevel.R3


def test_replay_is_deterministic() -> None:
    m = market()
    dates = [close_of(d) for d in m.days[500:520:5]]
    ev = label_drawdowns(m.inp.indices["SPX"])
    assert replay(market_evaluator(m.inp), dates, ev) == replay(market_evaluator(m.inp), dates, ev)


def test_evaluation_dates_are_datetimes() -> None:
    assert all(isinstance(close_of(d), datetime) for d in market().days[:3])
