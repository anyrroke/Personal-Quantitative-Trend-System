"""Phase 5 final-review remediation R5-01 .. R5-08 (2026-12-03, SYNTHETIC TEST DATA).

R5-06 (entry safety on frozen prices) lives in pqp.factors and is not changed here."""

import math
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

import pytest

from pqp.core.enums import Interval
from pqp.intelligence import mtf, risk
from pqp.intelligence.confidence import assess
from pqp.intelligence.impact import EXAMPLE_GRAPH
from pqp.intelligence.mtf import MTFReport, PeriodPattern
from pqp.intelligence.news import EventBook, NewsItem, classify
from pqp.intelligence.regime import analyse, closes_until, observe
from pqp.intelligence.replay import truncate
from pqp.intelligence.risk import market_risk, stock_risk
from pqp.intelligence.types import DataContext, Direction, SignalStatus
from tests.unit.factors.synthetic import AS_OF_DAY, CAL
from tests.unit.phase5.market_synthetic import build, close_of
from tests.unit.phase5.series_helpers import AS_OF, daily, weekly, zigzag

SESSION = CAL.session(AS_OF_DAY)
assert SESSION is not None
MID = SESSION.regular_open + timedelta(hours=1)  # 1h into the last session: its close unknown


def poisoned(s, factor: float = 0.7):  # type: ignore[no-untyped-def]
    last = s.bars[-1]
    bad = replace(last, close=last.close * factor, low=last.close * factor * 0.99)
    return replace(s, bars=(*s.bars[:-1], bad))


# ---- R5-01 point in time: filter on the bar END ------------------------------------------------


def test_r5_01_bar_of_a_running_session_is_not_used() -> None:
    s = daily(zigzag(300, 100, 0.002))
    assert closes_until(s, MID)[-1].ts < s.bars[-1].ts
    assert closes_until(s, AS_OF)[-1].ts == s.bars[-1].ts  # after the close it is used
    a = mtf.analyse_period(s, Interval.D1, MID)
    b = mtf.analyse_period(poisoned(s), Interval.D1, MID)
    assert a == b  # the unknown close cannot change anything
    ra, _, _ = stock_risk("ZZ", MID, mtf.analyse({Interval.D1: s}, MID), s, events=())
    rb, _, _ = stock_risk("ZZ", MID, mtf.analyse({Interval.D1: poisoned(s)}, MID),
                          poisoned(s), events=())  # fmt: skip
    assert (ra.level, ra.confirmation, ra.anticipation) == (rb.level, rb.confirmation,
                                                           rb.anticipation)  # fmt: skip


def test_r5_01_weekly_bar_is_used_only_after_the_week_ends() -> None:
    w = weekly(daily(zigzag(400, 100, 0.002)))
    last = w.bars[-1]
    p = mtf.analyse_period(w, Interval.W1, last.ts + timedelta(hours=2))
    assert p.last_bar_ts is not None and p.last_bar_ts < last.ts
    done = mtf.analyse_period(w, Interval.W1, AS_OF)  # AS_OF_DAY is the Friday of that week
    assert done.last_bar_ts == last.ts


def test_r5_01_replay_truncation_drops_a_forming_bar() -> None:
    m = build("BULL")
    mid = CAL.session(m.days[-1])
    assert mid is not None
    t = truncate(m.inp, mid.regular_open + timedelta(minutes=30))
    spx = t.indices["SPX"]
    assert spx.bars[-1].ts < mid.regular_open
    full = truncate(m.inp, close_of(m.days[-1]))
    assert full.indices["SPX"].bars[-1].ts == mid.regular_open


# ---- R5-02 non-finite macro values ---------------------------------------------------------------


def test_r5_02_nan_rate_point_is_dropped_not_an_ok_level() -> None:
    m = build("CRASH_REPLAY")
    t = truncate(m.inp, close_of(m.days[-1]))
    rates = {k: [*sorted(v)[:-1], (sorted(v)[-1][0], math.nan)] for k, v in t.rates.items()}
    obs = observe(replace(t, rates=rates))
    for k in rates:
        o = obs[f"{k}.level"]
        assert o.status == "OK" and o.value is not None and math.isfinite(o.value)
        assert o.value == sorted(t.rates[k])[-2][1]  # the newest FINITE point
    s = market_risk(analyse(replace(t, rates=rates)))
    assert s.anticipation is not None and math.isfinite(s.anticipation)
    all_nan = {k: [(d, math.inf) for d, _ in v] for k, v in t.rates.items()}
    obs2 = observe(replace(t, rates=all_nan))
    assert all(obs2[f"{k}.level"].status == "MISSING" for k in all_nan)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_r5_02_non_finite_component_is_missing(bad: float) -> None:
    c = risk._c("x", "ANTICIPATION", bad, 1.0, "e")
    assert c.risk is None and c.evidence == "MISSING"


# ---- R5-03 stale data ----------------------------------------------------------------------------


def test_r5_03_stale_market_data_is_never_r0() -> None:
    m = build("BULL")
    t = truncate(m.inp, close_of(m.days[-200]))
    late = replace(t, as_of=close_of(m.days[-1]))
    r = analyse(late)
    assert r.observations["SPX.structure"].status == "STALE"
    assert r.observations["VIX.level"].status == "STALE"
    assert r.observations["DGS10.level"].status == "STALE"
    s = market_risk(r)
    assert s.level is None and s.status == "INSUFFICIENT_DATA"
    fresh = market_risk(analyse(truncate(m.inp, close_of(m.days[-1]))))
    assert fresh.level is not None  # current data still scores


def test_r5_03_stale_period_and_stock_drawdown() -> None:
    s = daily(zigzag(300, 100, 0.002))
    later = AS_OF + timedelta(days=30)
    p = mtf.analyse_period(s, Interval.D1, later)
    assert p.status == "STALE" and "STALE_DATA" in p.flags
    rep = mtf.analyse({Interval.D1: s}, later)
    sc, _, _ = stock_risk("ZZ", later, rep, s, events=())
    dd = next(c for c in sc.components if c.name == "drawdown")
    assert dd.risk is None and sc.level is None


# ---- R5-04 missing news / entry state ------------------------------------------------------------


def _report() -> tuple[MTFReport, object]:
    closes = [100.0] * 200 + [100 * (1 - 0.0045) ** i for i in range(1, 61)]
    s = daily(closes)
    d1 = PeriodPattern(Interval.D1, "OK", 260, None, Direction.DOWN, -0.5, "STEADY", -0.01,
                       -0.01, "NEUTRAL", 1.0, "NONE")  # fmt: skip
    w1 = PeriodPattern(Interval.W1, "OK", 60, None, Direction.UP, 0.3)
    rep = MTFReport("mtf-v1", "UNVALIDATED", AS_OF,
                    MappingProxyType({Interval.D1: d1, Interval.W1: w1}), Direction.UNKNOWN,
                    0.5, ())  # fmt: skip
    return rep, s


def test_r5_04_no_news_feed_is_missing_not_zero_risk() -> None:
    rep, s = _report()
    sc, _, _ = stock_risk("ZZ", AS_OF, rep, s)  # type: ignore[arg-type]
    comps = {c.name: c for c in sc.components}
    for n in ("unconfirmed_bearish_events", "confirmed_bearish_fact"):
        assert comps[n].risk is None and comps[n].evidence == "MISSING"
    assert comps["overextended_chase"].risk is None  # no dual score -> no entry state
    assert sc.level == risk.RiskLevel.R2 and sc.coverage == pytest.approx(0.731, abs=1e-3)
    read, _, _ = stock_risk("ZZ", AS_OF, rep, s, events=())  # type: ignore[arg-type]
    rc = {c.name: c for c in read.components}
    assert rc["unconfirmed_bearish_events"].risk == 0.0 and rc["confirmed_bearish_fact"].risk == 0.0


# ---- R5-05 counter-evidence wording --------------------------------------------------------------


def test_r5_05_counter_evidence_says_the_risk_is_absent() -> None:
    rep, s = _report()
    sc, _, _ = stock_risk("ZZ", AS_OF, rep, s, events=())  # type: ignore[arg-type]
    assert sc.counter_evidence
    assert all(": not present (checked: " in x for x in sc.counter_evidence)


# ---- R5-07 future data time ----------------------------------------------------------------------


def test_r5_07_future_data_time_is_a_pit_violation() -> None:
    now = datetime(2026, 11, 13, 22, tzinfo=UTC)
    ctx = DataContext("x", now + timedelta(days=30), feed="REALTIME", timestamp_basis="VENDOR",
                      mapping_verified=True)  # fmt: skip
    c = assess(now, ctx, required=6, available=6, horizon=timedelta(days=2), consistency=1,
               model_confidence=1)  # fmt: skip
    assert c.status is SignalStatus.INSUFFICIENT_DATA and c.timeliness == 0.0
    assert any("PIT violation" in r for r in c.reasons)
    unknown = assess(now, replace(ctx, data_as_of=None), required=6, available=6,
                     horizon=timedelta(days=2), consistency=1, model_confidence=1)  # fmt: skip
    assert unknown.status is SignalStatus.STALE_DATA  # unchanged contract for unknown time


# ---- R5-08 impact / news -------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_r5_08_non_finite_return_is_no_price_data(bad: float) -> None:
    p = EXAMPLE_GRAPH.propagate("AI_CAPEX", 1, observed_returns={"GPU_SUPPLIERS": bad})
    assert {x.observed_reaction for x in p if x.affected == "GPU_SUPPLIERS"} == {"NO_PRICE_DATA"}


def test_r5_08_older_item_moves_first_published_back() -> None:
    t = datetime(2026, 11, 10, tzinfo=UTC)
    al = {"NVDA": ["nvidia"]}
    a = classify(NewsItem("wire", "u1", "Nvidia earnings beat estimates", "", t, t), al)
    b = classify(NewsItem("wire2", "u2", "Nvidia revenue record quarter results beat", "",
                          t - timedelta(days=1), t), al)  # fmt: skip
    book = EventBook()
    book.add(a)
    cl, outcome = book.add(b)
    assert outcome == "UPDATED"
    assert cl.first_published == min(i.item.published_at for i in cl.items) == t - timedelta(1)
