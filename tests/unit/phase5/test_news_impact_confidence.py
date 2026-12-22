"""Phase 5 addendum: news & event intelligence, impact graph; Phase 5-G signal confidence.

All news items are SIMULATED TEST DATA (no real feed is connected - BLOCKED).
"""

from datetime import UTC, datetime, timedelta

import pytest

from pqp.intelligence.confidence import UNVALIDATED_MODEL_CAP, SignalConfidence, assess
from pqp.intelligence.impact import EXAMPLE_GRAPH, Edge, ImpactGraph, describe, paths_for
from pqp.intelligence.news import EventBook, NewsItem, case_review, classify
from pqp.intelligence.types import DataContext, SignalStatus

T = datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
ALIASES = {"NVDA": ["nvidia"], "MU": ["micron"], "SECTOR:SEMIS": ["chipmaker", "chipmakers"]}


def item(title: str, body: str = "", *, url: str | None = None, kind: str = "MEDIA",
         source: str = "newswire", at: datetime = T) -> NewsItem:  # fmt: skip
    return NewsItem(source, url or f"https://example.test/{abs(hash(title + body))}", title, body,
                    at, at + timedelta(minutes=1), kind)  # fmt: skip


# ---- classification ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title,cats,direction",
    [("Federal Reserve announces rate cut", {"CENTRAL_BANK"}, "BULLISH"),
     ("Fed signals another rate hike", {"CENTRAL_BANK"}, "BEARISH"),
     ("Central bank holds rates steady", {"CENTRAL_BANK"}, "UNCLEAR"),
     ("Nvidia raises guidance after record revenue", {"GUIDANCE", "EARNINGS"}, "BULLISH"),
     ("Micron cuts full-year outlook on weak demand", {"GUIDANCE"}, "BEARISH"),
     ("HBM memory shortage eases", {"MEMORY"}, "UNCLEAR"),
     ("Regulator bans chip exports", {"REGULATORY", "SEMICONDUCTOR"}, "BEARISH"),
     ("Hyperscaler to increase capex for AI infrastructure", {"AI_CAPEX", "CLOUD"}, "BULLISH")],
)  # fmt: skip
def test_classification(title: str, cats: set[str], direction: str) -> None:
    c = classify(item(title), ALIASES)
    assert cats <= set(c.categories) and c.direction == direction


def test_whole_word_matching_regression() -> None:
    """'ban' must not match inside 'bank'; 'cut' inside 'rate cut' is not bearish."""
    c = classify(item("Central bank meeting today"), ALIASES)
    assert "REGULATORY" not in c.categories and c.direction == "UNCLEAR"
    assert classify(item("Fed delivers rate cut"), ALIASES).direction == "BULLISH"
    one = classify(item("Company raises outlook"), ALIASES).magnitude
    assert one == classify(item("Company raise outlook"), ALIASES).magnitude


def test_entities_from_aliases() -> None:
    c = classify(item("Nvidia and Micron lead chipmakers higher"), ALIASES)
    assert c.entities == ("MU", "NVDA", "SECTOR:SEMIS")


def test_evidence_types() -> None:
    assert classify(item("Nvidia reports earnings beat", kind="PRIMARY"),
                    ALIASES).evidence_type == "CONFIRMED_FACT"  # fmt: skip
    assert classify(item("Analyst upgrade: Nvidia price target raised"),
                    ALIASES).evidence_type == "ANALYST_OPINION"  # fmt: skip
    assert classify(item("Report: Nvidia supplier delay"),
                    ALIASES).evidence_type == "MEDIA_REPORT"  # fmt: skip


def test_magnitude_and_mitigation() -> None:
    small = classify(item("Nvidia delay"), ALIASES)
    big = classify(item("Nvidia shares plunge 15% on fraud probe"), ALIASES)
    assert big.magnitude > small.magnitude
    assert classify(item("Micron recall", "limited impact, one-time charge"), ALIASES).mitigating
    assert classify(item("Something happened"), ALIASES).magnitude <= 0.3


# ---- dedupe and clustering ---------------------------------------------------------------------


def test_duplicate_url_and_title_are_dropped() -> None:
    book = EventBook()
    a = classify(item("Nvidia raises guidance", url="https://x.test/1"), ALIASES)
    _, o1 = book.add(a)
    _, o2 = book.add(classify(item("Nvidia raises guidance", "other body",
                                   url="https://x.test/1"), ALIASES))  # fmt: skip
    _, o3 = book.add(classify(item("Nvidia raises guidance", url="https://y.test/2",
                                   source="other-wire"), ALIASES))  # fmt: skip
    assert (o1, o2, o3) == ("NEW", "DUPLICATE", "DUPLICATE") and book.duplicates == 2
    assert len(book.clusters) == 1


def test_same_event_updates_cluster_and_upgrades_evidence() -> None:
    book = EventBook()
    c1, o1 = book.add(classify(item("Report: Nvidia guidance raise expected"), ALIASES))
    c2, o2 = book.add(classify(item("Nvidia raises full-year guidance", kind="PRIMARY",
                                    source="company-press-release",
                                    at=T + timedelta(hours=5)), ALIASES))  # fmt: skip
    assert (o1, o2) == ("NEW", "UPDATED") and c2.event_id == c1.event_id
    assert c2.revision == 2 and c2.evidence_type == "CONFIRMED_FACT"
    assert c2.sources == ("company-press-release", "newswire")


def test_outside_window_or_opposite_direction_is_new_event() -> None:
    book = EventBook()
    book.add(classify(item("Nvidia raises guidance"), ALIASES))
    _, late = book.add(classify(item("Nvidia raises guidance again", at=T + timedelta(days=5)),
                                ALIASES))  # fmt: skip
    _, opp = book.add(classify(item("Nvidia cuts guidance"), ALIASES))
    assert late == "NEW" and opp == "NEW" and len(book.clusters) == 3


def test_macro_scope_and_case_review() -> None:
    book = EventBook()
    bull, _ = book.add(classify(item("Nvidia raises guidance"), ALIASES))
    book.add(classify(item("Analyst downgrade: Nvidia guidance at risk"), ALIASES))
    fed, _ = book.add(classify(item("Fed signals rate hike"), ALIASES))
    assert fed.scope == "MACRO" and bull.scope == "COMPANY_OR_INDUSTRY"
    review = case_review(bull, list(book.clusters.values()))
    assert review.counter_evidence and "counter-evidence present" in review.note
    assert "not confirmed by a primary source" in review.note
    lone = case_review(fed, [fed])
    assert "absence of evidence is not evidence of absence" in lone.note


# ---- impact graph ------------------------------------------------------------------------------


def test_fed_chain_direction_horizon_and_confidence() -> None:
    paths = EXAMPLE_GRAPH.propagate("FED_POLICY_TIGHTENING", +1)
    tech = next(p for p in paths if p.affected == "HIGH_VALUATION_TECH")
    assert tech.depth == 3 and tech.expected_direction == "DOWN"
    assert tech.horizon_days == (1, 45) and tech.confidence == pytest.approx(0.432)
    assert tech.status == "HYPOTHESIS" and len(tech.assumptions) == 3
    assert tech.observed_reaction == "NO_PRICE_DATA"
    easing = EXAMPLE_GRAPH.propagate("FED_POLICY_TIGHTENING", -1)
    assert next(p for p in easing if p.affected == "HIGH_VALUATION_TECH").expected_direction == "UP"


def test_ai_capex_chain_and_observed_reaction() -> None:
    paths = EXAMPLE_GRAPH.propagate(
        "AI_CAPEX",
        +1,
        observed_returns={
            "GPU_SUPPLIERS": 0.05,
            "MEMORY_SUPPLIERS": -0.04,
            "OPTICAL_SUPPLIERS": 0.002,
        },
    )
    by = {p.affected: p for p in paths}
    assert by["GPU_SUPPLIERS"].expected_direction == "UP"
    assert by["GPU_SUPPLIERS"].observed_reaction == "CONSISTENT"
    assert by["MEMORY_SUPPLIERS"].observed_reaction == "INCONSISTENT"
    assert by["OPTICAL_SUPPLIERS"].observed_reaction == "NOT_YET_OBSERVED"
    assert by["DATA_CENTER_INFRA"].observed_reaction == "NO_PRICE_DATA"
    assert "->" in describe(by["GPU_SUPPLIERS"])


def test_confidence_pruning_cycles_and_validation() -> None:
    g = ImpactGraph((Edge("A", "B", "DRIVES", 1, (1, 2), 0.5, "x"),
                     Edge("B", "A", "DRIVES", 1, (1, 2), 0.9, "cycle"),
                     Edge("B", "C", "DRIVES", -1, (1, 2), 0.2, "weak")))  # fmt: skip
    paths = g.propagate("A", 1, min_confidence=0.15)
    assert [p.affected for p in paths] == ["B"]  # A not revisited, C pruned (0.1 < 0.15)
    with pytest.raises(ValueError):
        g.propagate("A", 0)
    assert len(paths_for(EXAMPLE_GRAPH, ["AI_CAPEX", "FED_POLICY_TIGHTENING"], 1)) == 8


# ---- signal confidence -------------------------------------------------------------------------


def ctx(**kw: object) -> DataContext:
    base: dict[str, object] = {
        "source": "fake",
        "data_as_of": T,
        "feed": "HISTORICAL",
        "timestamp_basis": "VENDOR",
        "mapping_verified": True,
    }
    base.update(kw)
    return DataContext(**base)  # type: ignore[arg-type]


def run(c: DataContext, **kw: object) -> SignalConfidence:
    args: dict[str, object] = {
        "required": 5,
        "available": 5,
        "horizon": timedelta(days=1),
        "consistency": 0.9,
        "model_confidence": 0.9,
    }
    args.update(kw)
    return assess(T + timedelta(hours=2), c, **args)  # type: ignore[arg-type]


def test_confidence_status_precedence() -> None:
    assert run(ctx(), available=2).status is SignalStatus.INSUFFICIENT_DATA
    assert run(ctx(data_as_of=T - timedelta(days=5))).status is SignalStatus.STALE_DATA
    assert run(ctx(data_as_of=None)).status is SignalStatus.STALE_DATA
    assert run(ctx(cross_source="NOT_COMPARABLE")).status is SignalStatus.NOT_COMPARABLE
    assert run(ctx()).status is SignalStatus.UNVERIFIED_SIGNAL
    assert run(ctx(), model_validated=True).status is SignalStatus.OK


def test_unvalidated_model_is_capped_and_unknowns_reduce_trust() -> None:
    good = run(ctx())
    assert good.model == UNVALIDATED_MODEL_CAP
    weak = run(ctx(feed="UNKNOWN", timestamp_basis="RECEIVED", mapping_verified=False))
    assert weak.source_trust < good.source_trust
    assert any("latency unknown" in r for r in weak.reasons)
    assert any("not treated as real time" in r for r in weak.reasons)
    div = run(ctx(cross_source="DIVERGE"))
    assert div.consistency < good.consistency
    assert good.overall == min(
        good.completeness,
        good.timeliness,
        good.source_trust,
        good.consistency,
        good.model,
    )


def test_timeliness_decays_with_latency() -> None:
    fresh = run(ctx())
    late = run(ctx(data_as_of=T - timedelta(hours=30)))
    assert fresh.timeliness == 1.0 and late.timeliness < 1.0
