"""P2 R1: fact identity, conflicts, two time axes, publication events (SYNTHETIC data only)."""

import itertools
import random
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from pqp.core.fiscal import PeriodKind
from pqp.market_data.fundamentals.normalize import DATASET, standardize
from pqp.market_data.macro.normalize import to_versions
from pqp.market_data.pit.query import PitQuery
from pqp.market_data.pit.store import (
    PIT_RULE_VERSION,
    ConflictKind,
    FilingRank,
    Mode,
    PitConflict,
    PitConflictError,
    PitValue,
    PitVersion,
    PointInTimeStore,
    PublicationBasis,
    assert_no_lookahead,
)
from pqp.market_data.providers.base import MacroRequest
from pqp.market_data.providers.sec_edgar import parse_company_facts, parse_submissions
from tests.fakes.sec_fred import CIK_A, company_facts_a, submissions_a
from tests.unit.p2.helpers import RETRIEVED, fred, run


def t(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


KEY = ("sec_fact", "0000999999", "revenue", ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30)))
PUB, K1 = t(2025, 11, 14, 22), t(2025, 11, 20)


def v(val: Any, src: str = "A#us-gaap:Revenues", pub: datetime | None = PUB,
      known: datetime = K1, rank: int = FilingRank.ORIGINAL,
      basis: PublicationBasis = PublicationBasis.ACCEPTANCE_CONSERVATIVE,
      key: tuple[Any, ...] = KEY) -> PitVersion:  # fmt: skip
    return PitVersion(key[0], key[1], key[2], key[3], None if val is None else Decimal(val), pub,
                      known, src, rank=rank, publication_basis=basis,
                      publication_rule="sec-pub-v1")  # fmt: skip


def store_of(*versions: PitVersion) -> PointInTimeStore:
    s = PointInTimeStore()
    s.add_many(versions)
    return s


def snapshot(s: PointInTimeStore, key: Any = KEY) -> Any:
    """Order-free canonical view of everything a query can observe."""
    probes = [t(2025, 11, 1), t(2025, 11, 15), t(2026, 1, 21), t(2027, 1, 1)]
    knowns = [None, t(2025, 11, 25), t(2026, 1, 25), t(2026, 3, 1)]
    out = []
    for a, k in itertools.product(probes, knowns):
        r = s.resolve(key, a, k)
        out.append(None if r is None else (type(r).__name__, r.value, r.published_at,
                                           tuple(r.record_ids)))  # fmt: skip
    for k in knowns:
        out.append([(seg.valid_from, seg.valid_to, type(seg.result).__name__, seg.result.value,
                     seg.superseded) for seg in s.timeline(key, k)])  # fmt: skip
        out.append([(c.kind, c.record_ids, c.recorded_at) for c in s.conflicts(k)])
        out.append(s.fingerprint(k))
    return out


# ---- R1-1 identity, duplicates, conflicts ----------------------------------------------------


def test_same_fact_same_value_is_deduplicated() -> None:
    s = PointInTimeStore()
    stats = s.add_many([v(460), v(460)])
    assert (stats.added, stats.duplicates, stats.publication_events) == (1, 1, 1)
    assert len(s) == 1 and len(s.records(KEY)) == 1


def test_same_logical_fact_different_value_keeps_both_and_registers_conflict() -> None:
    s = PointInTimeStore()
    stats = s.add_many([v(460), v(461, known=t(2025, 11, 21))])
    assert (stats.added, stats.conflicts) == (2, 1)
    recs = s.records(KEY)
    assert {r.value for r in recs} == {Decimal(460), Decimal(461)} and len(s) == 2
    [conflict] = s.conflicts()
    assert conflict.kind is ConflictKind.SAME_SOURCE and set(conflict.record_ids) == {
        r.record_id for r in recs}  # fmt: skip
    assert conflict.recorded_at == t(2025, 11, 21)  # when the second record became known
    r = s.resolve(KEY, t(2026, 1, 1))
    assert isinstance(r, PitConflict) and r.kind is ConflictKind.SAME_SOURCE and r.value is None
    assert {c.value for c in r.candidates} == {Decimal(460), Decimal(461)}


def test_evidence_of_every_observation_is_kept() -> None:
    s = store_of(v(460, known=t(2025, 11, 25)), v(460, known=t(2025, 11, 20)))
    [rec] = s.records(KEY)
    assert [o.retrieved_at for o in rec.observations] == [t(2025, 11, 20), t(2025, 11, 25)]
    assert rec.knowledge_time == t(2025, 11, 20)
    assert not any(hasattr(s, name) for name in ("remove", "delete", "update", "replace"))


# ---- R1-3 cross source, ranks ------------------------------------------------------------------


def test_cross_source_same_value_returns_value_with_all_sources() -> None:
    a = store_of(v(460, src="B#t"), v(460, src="A#t"))
    b = store_of(v(460, src="Y#t"), v(460, src="Z#t"))
    ra, rb = a.resolve(KEY, t(2026, 1, 1)), b.resolve(KEY, t(2026, 1, 1))
    assert isinstance(ra, PitValue) and ra.sources == ("A#t", "B#t") and ra.value == 460
    assert isinstance(rb, PitValue) and rb.value == ra.value  # independent of source naming


def test_cross_source_different_value_is_a_conflict() -> None:
    s = store_of(v(460, src="A#t"), v(470, src="B#t"))
    r = s.resolve(KEY, t(2026, 1, 1))
    assert isinstance(r, PitConflict) and r.kind is ConflictKind.CROSS_SOURCE
    assert [c.source_id for c in r.candidates] == ["A#t", "B#t"]  # display order only
    flipped = store_of(v(460, src="Z#t"), v(470, src="B#t"))
    assert isinstance(flipped.resolve(KEY, t(2026, 1, 1)), PitConflict)


def test_amendment_wins_at_the_same_instant_and_original_is_never_effective() -> None:
    s = store_of(v(460, src="A#t"), v(470, src="B#t", rank=FilingRank.AMENDMENT))
    r = s.resolve(KEY, t(2026, 1, 1))
    assert isinstance(r, PitValue) and r.value == 470 and r.rank == FilingRank.AMENDMENT
    [segment] = s.timeline(KEY)
    original = next(x for x in s.records(KEY) if x.value == 460)
    assert segment.superseded == (original.record_id,)
    later = store_of(v(460, src="A#t", pub=t(2026, 1, 20, 17)),
                     v(470, src="B#t", rank=FilingRank.AMENDMENT))  # fmt: skip
    assert later.resolve(KEY, t(2026, 2, 1)).value == 460  # type: ignore[union-attr]  # later wins


def test_timeline_is_contiguous_without_zero_length_segments() -> None:
    rng = random.Random(11)
    for _ in range(300):
        pubs = [PUB + timedelta(hours=rng.choice([0, 0, 5, 30, 400])) for _ in range(5)]
        versions = [v(rng.choice([1, 2, 3]), src=f"S{i}#t", pub=p,
                      rank=rng.choice([0, 0, 1])) for i, p in enumerate(pubs)]  # fmt: skip
        segs = store_of(*versions).timeline(KEY)
        assert segs and segs[-1].valid_to is None
        for a, b in itertools.pairwise(segs):
            assert a.valid_to == b.valid_from and a.valid_from < b.valid_from


# ---- order independence ------------------------------------------------------------------------


def test_results_do_not_depend_on_insertion_order() -> None:
    versions = [
        v(460, src="A#t"),  # original
        v(460, src="A#t"),  # duplicate
        v(461, src="A#t", known=t(2026, 1, 22)),  # same-source conflict learned later
        v(470, src="B#t", pub=t(2026, 1, 20, 17), rank=FilingRank.AMENDMENT),
        v(470, src="C#t", pub=t(2026, 1, 20, 17), rank=FilingRank.AMENDMENT),  # agrees
        v(460, src="A#t", pub=t(2025, 11, 15, 5), known=t(2025, 12, 1),
          basis=PublicationBasis.FILING_DATE_END_OF_DAY),  # later publication observation
    ]  # fmt: skip
    expected = snapshot(store_of(*versions))
    for perm in itertools.permutations(versions):
        assert snapshot(store_of(*perm)) == expected


# ---- R1-2 publication events and two time axes ------------------------------------------------


def test_publication_correction_events_are_append_only() -> None:
    s = store_of(
        v(460, pub=t(2025, 11, 15, 5), known=t(2025, 11, 20),
          basis=PublicationBasis.FILING_DATE_END_OF_DAY),  # first: date-only, end of day
        v(460, pub=t(2025, 11, 14, 22), known=t(2025, 12, 1)),  # acceptance found: EARLIER
        v(460, pub=t(2025, 11, 16, 0), known=t(2026, 1, 5),
          basis=PublicationBasis.MANUAL_REVIEW),  # review: later
    )  # fmt: skip
    hist = s.publication_history((KEY, "A#us-gaap:Revenues"))
    assert [h.effect for h in hist] == ["INITIAL", "EARLIER_IGNORED", "LATER_ADOPTED"]
    assert hist[1].previous_published_at == hist[1].new_published_at == t(2025, 11, 15, 5)
    assert hist[2].previous_published_at == t(2025, 11, 15, 5)
    assert hist[2].new_published_at == t(2025, 11, 16, 0)
    assert all(h.event.rule_version == "sec-pub-v1" and h.event.event_id for h in hist)
    assert all(h.event.record_id == s.records(KEY)[0].record_id for h in hist)
    first = s.resolve(KEY, t(2025, 11, 16, 0), known_at=t(2025, 12, 31))
    assert (
        isinstance(first, PitValue)
        and first.publication_basis is PublicationBasis.FILING_DATE_END_OF_DAY
    )
    assert not first.published_at_exact  # derived time is flagged, not presented as the truth
    assert s.resolve(KEY, t(2025, 11, 15, 12), known_at=t(2025, 12, 31)) is not None
    assert s.resolve(KEY, t(2025, 11, 15, 12)) is None  # with the review: public only at 16th


def test_known_at_isolates_later_corrections_and_conflicts() -> None:
    s = store_of(v(460), v(460, pub=t(2025, 11, 20), known=t(2026, 1, 5)),
                 v(461, known=t(2026, 2, 1)))  # fmt: skip
    before = s.resolve(KEY, t(2025, 11, 16), known_at=t(2025, 12, 1))
    assert isinstance(before, PitValue) and before.value == 460
    assert s.resolve(KEY, t(2025, 11, 16), known_at=t(2026, 1, 10)) is None  # correction known
    assert isinstance(s.resolve(KEY, t(2026, 1, 1), known_at=t(2026, 1, 31)), PitValue)
    assert isinstance(s.resolve(KEY, t(2026, 1, 1), known_at=t(2026, 2, 1)), PitConflict)
    assert s.conflicts(known_at=t(2026, 1, 31)) == []


def test_as_of_blocks_future_data() -> None:
    s = store_of(v(460))
    assert s.resolve(KEY, PUB - timedelta(microseconds=1)) is None
    assert s.resolve(KEY, PUB) is not None  # inclusive at the exact instant
    rng = random.Random(3)
    big = store_of(*[v(rng.choice([1, 2]), src=f"S{i}#t", pub=PUB + timedelta(days=i * 7),
                       known=PUB + timedelta(days=i * 7 + 3)) for i in range(12)])  # fmt: skip
    for _ in range(500):
        a = PUB + timedelta(hours=rng.randint(-100, 3000))
        k = rng.choice([None, a, a + timedelta(days=10)])
        r = big.resolve(KEY, a, k)
        assert_no_lookahead([r], a, k)


def test_known_at_equal_to_as_of_simulates_what_was_known() -> None:
    late_capture = v(460, known=t(2026, 3, 1))  # published 2025-11-14, captured months later
    s = store_of(late_capture)
    assert s.resolve(KEY, t(2026, 1, 1), known_at=t(2026, 1, 1)) is None
    assert s.resolve(KEY, t(2026, 1, 1)) is not None  # with today's knowledge it is visible


def test_fixed_parameters_reproduce_and_record_run_parameters() -> None:
    s = store_of(v(460), v(470, src="B#t", pub=t(2026, 1, 20, 17), rank=FilingRank.AMENDMENT))
    k = t(2026, 2, 1)
    first = (s.resolve(KEY, t(2026, 3, 1), k), s.timeline(KEY, k), s.fingerprint(k))
    s.add_many([v(471, src="B#t", pub=t(2026, 1, 20, 17), rank=FilingRank.AMENDMENT,
                  known=t(2026, 4, 1))])  # later knowledge: a conflict  # fmt: skip
    again = (s.resolve(KEY, t(2026, 3, 1), k), s.timeline(KEY, k), s.fingerprint(k))
    assert first == again
    assert isinstance(s.resolve(KEY, t(2026, 3, 1)), PitConflict)
    params = s.run_parameters(t(2026, 3, 1), k, ("sec-standardize-v1",), "sec-metric-map-v1")
    assert params.data_fingerprint == first[2] and params.pit_rule_version == PIT_RULE_VERSION


# ---- conflicts in modes and derived metrics -------------------------------------------------


def test_default_returns_conflict_and_strict_raises() -> None:
    s = store_of(v(460), v(461, known=t(2025, 11, 21)))
    assert isinstance(s.resolve(KEY, t(2026, 1, 1)), PitConflict)
    with pytest.raises(PitConflictError, match="SAME_SOURCE"):
        s.resolve(KEY, t(2026, 1, 1), mode=Mode.STRICT)
    with pytest.raises(PitConflictError):
        PitQuery(s).financials("0000999999", "revenue", PeriodKind.ANNUAL, t(2026, 1, 1),
                               mode=Mode.STRICT)  # fmt: skip


@pytest.fixture
def sec_store() -> PointInTimeStore:
    sub = parse_submissions(submissions_a(), [])
    acc = {f.accession_no: f.accepted_raw for f in sub.filings}
    std = standardize(parse_company_facts(company_facts_a(), acc, RETRIEVED).facts, "0930")
    store = PointInTimeStore()
    store.add_many(std.versions())
    return store


def _conflicting(store: PointInTimeStore, metric: str, period: tuple[Any, ...]) -> None:
    key = (DATASET, CIK_A, metric, period)
    [rec] = store.records(key)
    store.add(replace(rec.version, value=(rec.value or 0) + 1, retrieved_at=t(2026, 12, 1)))


def test_conflicting_input_makes_derived_metrics_unavailable(sec_store: PointInTimeStore) -> None:
    q = PitQuery(sec_store)
    fy = ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30))
    assert q.derived(CIK_A, "free_cash_flow", fy, t(2025, 11, 15)).value == 150
    _conflicting(sec_store, "capex", fy)
    blocked = q.derived(CIK_A, "free_cash_flow", fy, t(2025, 11, 15))
    assert blocked.value is None and "capex" in blocked.conflicts[0]
    assert "input conflict" in (blocked.reason or "")
    known_before = q.derived(CIK_A, "free_cash_flow", fy, t(2025, 11, 15), known_at=t(2026, 11, 20))
    assert known_before.value == 150  # the conflict was learned only on 2026-12-01
    _conflicting(sec_store, "revenue", ("NINE_MONTHS", date(2024, 10, 1), date(2025, 6, 30)))
    qs = q.quarters(CIK_A, "revenue", t(2025, 11, 15))
    q3 = next(x for x in qs if x.period_end == date(2025, 6, 30))
    assert q3.value is None and q3.conflicts
    assert not any(x.period_end == date(2025, 9, 30) for x in qs)  # chain stops, nothing chosen
    ttm = q.ttm(CIK_A, "revenue", t(2025, 11, 15))
    assert ttm.value is None


def test_fred_conflict_handling() -> None:
    p, _ = fred()
    info, _ = run(p.fetch_series_info("ZZGDP"))
    rows = run(p.fetch_vintages(MacroRequest(source_series_id="ZZGDP", vintages=True))).records
    versions, _ = to_versions(rows, info)
    store = PointInTimeStore()
    store.add_many(versions)
    first = next(x for x in versions if x.vintage_date == date(2025, 7, 30))
    store.add(replace(first, value=Decimal(1), retrieved_at=t(2026, 12, 1)))
    q = PitQuery(store)
    obs = {d: (val, r) for d, val, r in q.macro("ZZGDP", t(2025, 8, 15))}
    val, r = obs[date(2025, 4, 1)]
    assert val is None and isinstance(r, PitConflict) and r.kind is ConflictKind.SAME_SOURCE
    later = {d: val for d, val, _ in q.macro("ZZGDP", t(2025, 10, 1))}
    assert later[date(2025, 4, 1)] == Decimal("102.0") * 1_000_000_000  # newer vintage unaffected
    with pytest.raises(PitConflictError):
        q.macro("ZZGDP", t(2025, 8, 15), mode=Mode.STRICT)
    assert q.macro("ZZGDP", t(2025, 8, 15), known_at=t(2026, 11, 20))[0][1] is not None


def test_publication_basis_and_rules_are_recorded(sec_store: PointInTimeStore) -> None:
    date_only = sec_store.resolve(
        (DATASET, CIK_A, "revenue", ("QUARTER", date(2025, 10, 1), date(2025, 12, 31))),
        t(2026, 3, 1))  # fmt: skip
    accepted = sec_store.resolve(
        (DATASET, CIK_A, "revenue", ("QUARTER", date(2024, 10, 1), date(2024, 12, 31))),
        t(2026, 3, 1))  # fmt: skip
    assert isinstance(date_only, PitValue) and isinstance(accepted, PitValue)
    assert date_only.publication_basis is PublicationBasis.FILING_DATE_END_OF_DAY
    assert accepted.publication_basis is PublicationBasis.ACCEPTANCE_CONSERVATIVE
    assert not date_only.published_at_exact and not accepted.published_at_exact
    p, _ = fred()
    rows = run(p.fetch_vintages(MacroRequest(source_series_id="ZZPAY"))).records
    versions, _ = to_versions(rows, None)
    assert versions[0].publication_basis is PublicationBasis.FRED_VINTAGE_END_OF_DAY
    assert versions[0].publication_rule == "fred-pub-v1"
