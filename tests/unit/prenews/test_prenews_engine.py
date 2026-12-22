"""MI-5B engine with MOCKED / SIMULATED data (never live data)."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

from pqp.intelligence.prenews.alerts import DISCLAIMER, PreNewsAlertBook, monitoring_interval
from pqp.intelligence.prenews.config import DEFAULT_CONFIG as CFG
from pqp.intelligence.prenews.detectors import (
    classify_news,
    cross_asset_sync,
    news_cluster,
    options_activity,
    probability_moves,
    tod_relative_volume,
)
from pqp.intelligence.prenews.levels import AlertLevel, assess
from pqp.intelligence.prenews.replay import EventCase, precision_recall, replay
from pqp.intelligence.prenews.signals import Family, Signal
from pqp.intelligence.prenews.stats import percentile_rank, robust_z

T0 = datetime(2026, 11, 20, 14, 30, tzinfo=UTC)


def sig(fam: Family, group: str, t: datetime, strength: float = 5.0, **kw: object) -> Signal:
    base = dict(
        family=fam,
        kind=f"{fam.value.lower()}_x",
        subject="NVDA",
        event_key="NVDA:LEAD",
        independence_group=group,
        observed_at=t,
        known_at=t,
        source="test",
        strength=strength,
        reliability=0.8,
        persistence=2,
    )
    base.update(kw)
    return Signal(**base)  # type: ignore[arg-type]


def test_stats() -> None:
    assert robust_z(10, [1, 2, 3, 2, 1, 2, 3]) is not None and robust_z(1, [1, 1, 1]) is None
    assert percentile_rank(5, [1, 5, 9]) == 0.5


def test_correlated_signals_count_once_and_single_family_is_level1() -> None:
    a = sig(Family.STOCK, "tape:NVDA", T0, kind="rvol")
    b = sig(Family.STOCK, "tape:NVDA", T0, kind="velocity")
    r = assess([a, b], T0, CFG)
    assert r.level is AlertLevel.SINGLE_SOURCE and len(r.groups) == 1
    assert any("not counted again" in x for x in r.reasons)


def test_multi_family_level2_and_level3_conditions() -> None:
    sigs = [
        sig(Family.PREDICTION_MARKET, "pm:x", T0),
        sig(Family.STOCK, "tape:NVDA", T0),
        sig(Family.NEWS, "news:x", T0, category="LEADERSHIP"),
    ]
    r = assess(sigs, T0, CFG)
    assert r.level >= AlertLevel.CORRELATED
    weak = [
        sig(Family.PREDICTION_MARKET, "pm:x", T0, strength=3.0, reliability=0.3, persistence=1),
        sig(Family.NEWS, "news:x", T0, strength=3.0, reliability=0.3, persistence=1),
    ]
    assert assess(weak, T0, CFG).level is AlertLevel.SINGLE_SOURCE  # evidence too low
    assert r.level is AlertLevel.HIGH_IMPACT_POTENTIAL or "not Level 3" in " ".join(r.reasons)


def test_level4_only_from_official_and_stale_or_future_ignored() -> None:
    off = sig(Family.CORPORATE, "official:x", T0, official=True, evidence="8-K accepted")
    assert assess([off], T0, CFG).level is AlertLevel.VERIFIED_MAJOR_EVENT
    future = sig(Family.STOCK, "tape:NVDA", T0 + timedelta(hours=1))
    stale = sig(Family.NEWS, "news:x", T0 - timedelta(hours=4))
    assert assess([future, stale], T0, CFG).level is AlertLevel.NORMAL


def test_replay_is_point_in_time_and_measures_lead_time() -> None:
    pub = T0 + timedelta(hours=3)
    sigs = [
        sig(Family.PREDICTION_MARKET, "pm:x", T0 + timedelta(hours=1)),
        sig(Family.STOCK, "tape:NVDA", T0 + timedelta(hours=1, minutes=10)),
    ]
    times = [T0 + timedelta(minutes=10 * i) for i in range(20)]
    r = replay(sigs, times, EventCase("NVDA:LEAD", pub), CFG)
    assert r.detected_before_public and r.lead_time == timedelta(hours=1, minutes=50)
    early = [s for s in r.steps if s.t < T0 + timedelta(hours=1, minutes=10)]
    assert all(s.level < AlertLevel.CORRELATED for s in early)  # nothing before it was known
    none = replay(sigs, times, None, CFG)
    pr = precision_recall([(r, True), (none, False)])
    assert pr["tp"] == 1 and pr["fp"] == 1 and pr["precision"] == 0.5


def test_alert_dedup_and_text() -> None:
    book = PreNewsAlertBook(CFG)
    sigs = [sig(Family.PREDICTION_MARKET, "pm:x", T0), sig(Family.STOCK, "tape:NVDA", T0)]
    a1 = book.update("NVDA:LEAD", assess(sigs, T0, CFG), T0, ["NVDA", "SMH"])
    a2 = book.update(
        "NVDA:LEAD",
        assess(sigs, T0 + timedelta(minutes=5), CFG),
        T0 + timedelta(minutes=5),
        ["SOX"],
    )
    assert a1 is not None and a2 is not None and a2.alert_id == a1.alert_id and a2.revision == 2
    txt = a2.render()
    assert "PRE-NEWS ANOMALY DETECTED" in txt and DISCLAIMER in txt and "SOX" in txt
    assert "leaked" in DISCLAIMER and "NOT" in DISCLAIMER
    assert book.update("X", assess([], T0, CFG), T0) is None


def test_detectors_need_history_and_find_a_simulated_jump() -> None:
    rnd = random.Random(1)
    pts = [(T0 + timedelta(minutes=i), 0.2 + rnd.gauss(0, 0.002)) for i in range(120)]
    pts += [(T0 + timedelta(minutes=120 + i), 0.2 + 0.01 * i) for i in range(20)]  # SIMULATED
    d = probability_moves("ZZ-MKT", "ZZ:E", pts, [100.0] * len(pts), timedelta(minutes=1), CFG)
    assert d.signals and all(s.known_at == s.observed_at + timedelta(minutes=1) for s in d.signals)
    short = probability_moves("ZZ-MKT", "ZZ:E", pts[:10], [], timedelta(0), CFG)
    assert not short.signals and "needed" in short.notes[0]
    assert options_activity("ZZ", "ZZ:E", [(T0, 1.0, 1.0, None)], CFG).notes
    bars = []
    for day in range(12):
        for slot in range(3):
            t = T0 + timedelta(days=day, minutes=15 * slot)
            vol = 1000.0 * (slot + 1) * (8 if (day == 11 and slot == 1) else 1)  # SIMULATED
            bars.append((t, f"REG-{slot}", 100.0 + 0.01 * day, vol))
    tv = tod_relative_volume("ZZ", "ZZ:E", bars, CFG)
    assert len(tv.signals) == 1 and tv.signals[0].value == 8.0  # slot-adjusted, not raw size


def test_news_cluster_classification_and_cross_asset() -> None:
    assert classify_news("NVIDIA files Form 8-K", "MEDIA") == "OFFICIAL"
    assert classify_news("Huang in talks over comeback, report says", "MEDIA") == "RUMOR_UNVERIFIED"
    items = [
        (T0, T0 + timedelta(minutes=2), f"src{i}", "Huang in talks, sources say", "MEDIA")
        for i in range(3)
    ]
    d = news_cluster("NVIDIA", "NVDA:LEAD", items, T0 + timedelta(minutes=5), CFG, "LEADERSHIP")
    assert d.signals and "CONTAINS_RUMOR" in d.signals[0].flags
    before = news_cluster("NVIDIA", "NVDA:LEAD", items, T0 + timedelta(minutes=1), CFG)
    assert not before.signals  # not yet fetched -> not known
    x = cross_asset_sync("E", {"NVDA": 3.0, "SMH": 2.5, "SOX": 2.2, "QQQ": 0.1}, T0, T0, CFG)
    assert x.signals and x.signals[0].value == 0.75


def test_monitoring_interval_respects_provider_minimums() -> None:
    iv = monitoring_interval(AlertLevel.CORRELATED, CFG, {"kalshi": 30.0, "yahoo": 120.0})
    assert iv == {"kalshi": 60.0, "yahoo": 120.0}
    assert monitoring_interval(AlertLevel.NORMAL, CFG, {"kalshi": 30.0})["kalshi"] == 300.0
