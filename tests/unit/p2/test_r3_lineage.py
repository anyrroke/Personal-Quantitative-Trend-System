"""P2 R3: fact_key, StandardFact <-> XBRL linkage, derived-value lineage and the 0005
unique-key / append-only semantics simulated in memory (SYNTHETIC data only)."""

import subprocess
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from pqp.core.models.pit import XbrlFact, xbrl_fact_key
from pqp.market_data.fundamentals import derive
from pqp.market_data.fundamentals.normalize import StandardFact, standardize, to_version
from pqp.market_data.fundamentals.persistence import InMemoryFundRepository, WriteOutcome
from pqp.market_data.pit.store import PointInTimeStore, PublicationBasis
from pqp.market_data.providers.base import MacroRequest
from tests.fakes.sec_fred import CIK_A
from tests.unit.p2.helpers import RETRIEVED, fred, run, sec

LATER = datetime(2026, 12, 31, tzinfo=UTC)


def company() -> tuple[list[XbrlFact], list[StandardFact]]:
    s, _ = sec()
    bundle = run(s.fetch_xbrl_company(CIK_A))
    std = standardize(bundle.facts.records, bundle.fiscal_year_end)
    return list(bundle.facts.records), std.facts


def loaded() -> tuple[PointInTimeStore, dict[str, StandardFact]]:
    _, facts = company()
    store = PointInTimeStore()
    store.add_many(to_version(f) for f in facts)
    return store, {f.std_key: f for f in facts}


# ---- R3-06 fact_key ---------------------------------------------------------------------------


def test_fact_key_is_deterministic_across_processes() -> None:
    args = ("0000999999", "us-gaap", "Revenues", "USD", "0000999999-25-000005",
            date(2024, 10, 1), date(2025, 9, 30))  # fmt: skip
    here = xbrl_fact_key(*args)
    script = ("from datetime import date; from pqp.core.models.pit import xbrl_fact_key as k; "
              "print(k('0000999999','us-gaap','Revenues','USD','0000999999-25-000005',"
              "date(2024,10,1),date(2025,9,30)))")  # fmt: skip
    other = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                           check=True).stdout.strip()  # fmt: skip
    assert here == other and len(here) == 64
    for i, changed in enumerate(["0000999998", "dei", "Revenue", "EUR", "0000999999-25-000006",
                                 None, date(2025, 9, 29)]):  # fmt: skip
        mutated = list(args)
        mutated[i] = changed
        assert xbrl_fact_key(*mutated) != here, i


def test_fact_key_ignores_value_and_publication() -> None:
    facts, _ = company()
    f = facts[0]
    later = f.model_copy(update={"value": f.value + 1, "published_at": LATER,
                                 "knowledge_time": LATER})  # fmt: skip
    assert later.fact_key == f.fact_key


def test_every_standard_fact_links_to_its_reported_xbrl_fact() -> None:
    facts, std = company()
    by_key = {f.fact_key: f for f in facts}
    assert std
    for s in std:
        source = by_key[s.source_fact_key]
        assert (source.value, source.accession_no, source.tag) == (s.value, s.accession_no, s.tag)
        assert all(k in by_key for k in s.alternate_fact_keys)
    assert len({s.std_key for s in std}) == len(std)
    assert any(s.alternate_fact_keys for s in std)  # Revenues vs RevenueFromContract... (Q1)


# ---- R3-07 recomputable lineage ---------------------------------------------------------------


def check_lineage(d: derive.DerivedValue, known: dict[str, StandardFact]) -> None:
    assert d.available and d.lineage
    assert d.value == derive.recompute(d.lineage)
    assert d.published_at == max(r.published_at for r in d.lineage)
    for r in d.lineage:
        std = known[r.std_key]
        assert (std.source_fact_key, std.metric, std.value) == (r.fact_key, r.metric, r.value)
        assert r.coefficient in (1, -1)


def test_fcf_lineage_recomputes() -> None:
    store, known = loaded()
    fy = ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30))
    fcf = derive.derived(store, CIK_A, "free_cash_flow", fy, LATER)
    check_lineage(fcf, known)
    assert [(r.metric, r.coefficient) for r in fcf.lineage] == [
        ("operating_cash_flow", 1), ("capex", -1)]  # fmt: skip


def test_derived_quarter_and_ttm_lineage_recompute() -> None:
    store, known = loaded()
    qs = derive.quarters(store, CIK_A, "revenue", LATER)
    q4 = next(q for q in qs if q.period_end == date(2025, 9, 30))
    check_lineage(q4, known)
    assert sorted(r.coefficient for r in q4.lineage) == [-1, 1]  # FY(+1) - 9M(-1)
    for q in qs:
        check_lineage(q, known)
    ttm = derive.ttm(store, CIK_A, "revenue", LATER)
    check_lineage(ttm, known)
    assert ttm.value == sum((q.value or Decimal(0) for q in qs[-4:]), Decimal(0))


def test_unavailable_values_have_no_lineage() -> None:
    store, _ = loaded()
    d = derive.derived(store, CIK_A, "total_debt", ("INSTANT", None, date(2025, 9, 30)), LATER)
    assert not d.available and d.lineage == ()


# ---- R3-08 unique keys / append-only, revised plan 3.3 ---------------------------------------


def test_identical_reimport_inserts_nothing() -> None:
    facts, std = company()
    repo = InMemoryFundRepository()
    first = repo.ingest_company(facts, std, RETRIEVED)
    again = repo.ingest_company(facts, std, RETRIEVED + timedelta(days=1))
    keys = {f.fact_key for f in facts}
    # the fixture reports GrossProfit twice in one filing with 50 and 51: one conflict row
    assert first["xbrl_inserted"] == len(keys) and first["xbrl_conflict"] == len(facts) - len(keys)
    assert first["std_inserted"] == len(std)
    conflicts = list(repo.fact_conflicts)
    assert [repo.xbrl_facts[c.fact_key].tag for c in conflicts] == ["GrossProfit"]
    assert set(again) == {"xbrl_duplicate", "event_duplicate", "std_duplicate"}
    assert repo.fact_conflicts == conflicts  # nothing new on re-import


def test_same_fact_new_publication_time_adds_an_event_only() -> None:
    facts, std = company()
    repo = InMemoryFundRepository()
    repo.ingest_company(facts, std, RETRIEVED)
    f = next(x for x in facts if x.accepted_at is not None)
    events_before = len(repo.publication_events)
    later_pub = f.published_at + timedelta(hours=6)
    k3 = RETRIEVED + timedelta(days=30)
    outcome = repo.record_publication(f, k3, basis=PublicationBasis.MANUAL_REVIEW,
                                      published_at=later_pub,
                                      reason="review: acceptance read in ET")  # fmt: skip
    assert outcome is WriteOutcome.INSERTED
    assert repo.record_xbrl(f) is WriteOutcome.DUPLICATE
    assert len(repo.publication_events) == events_before + 1
    assert repo.effective_publication(f.accession_no, RETRIEVED) == f.published_at  # old K
    assert repo.effective_publication(f.accession_no, k3) == later_pub  # max, from K3 on
    earlier = f.published_at - timedelta(hours=6)
    repo.record_publication(f, k3 + timedelta(days=1), basis=PublicationBasis.MANUAL_REVIEW,
                            published_at=earlier)  # fmt: skip
    assert repo.effective_publication(f.accession_no, LATER) == later_pub  # never earlier
    with pytest.raises(ValueError, match="not allowed"):
        repo.record_publication(f, k3, basis=PublicationBasis.FRED_VINTAGE_END_OF_DAY)


def test_same_fact_other_value_is_a_conflict_row() -> None:
    facts, std = company()
    repo = InMemoryFundRepository()
    repo.ingest_company(facts, std, RETRIEVED)
    f = facts[0]
    changed = f.model_copy(update={"value": f.value + 1, "knowledge_time": LATER})
    assert repo.record_xbrl(changed) is WriteOutcome.CONFLICT
    assert repo.record_xbrl(changed) is WriteOutcome.DUPLICATE  # UNIQUE (fact_key, value)
    rescaled = f.model_copy(update={"value": Decimal(f"{f.value}.000")})
    assert repo.record_xbrl(rescaled) is WriteOutcome.DUPLICATE  # numerically equal (F-1)
    (conflict,) = [c for c in repo.fact_conflicts if c.fact_key == f.fact_key]
    assert conflict.fact_key == f.fact_key and conflict.recorded_at == LATER
    assert repo.xbrl_facts[f.fact_key].value == f.value  # the original row is untouched


def test_amendment_and_transform_upgrade_insert_new_rows() -> None:
    facts, std = company()
    repo = InMemoryFundRepository()
    repo.ingest_company(facts, std, RETRIEVED)
    s = std[0]
    upgraded = replace(s, transform_version="sec-standardize-v2")
    outcome, row = repo.record_standardized(upgraded)
    assert outcome is WriteOutcome.INSERTED and row.std_key != s.std_key
    amendments = [x for x in facts if x.is_amendment]
    assert amendments and all(repo.xbrl_facts[a.fact_key].form == "10-K/A" for a in amendments)
    orphan = replace(s, source_fact_key="0" * 64)
    with pytest.raises(LookupError, match="FK"):
        repo.record_standardized(orphan)


def test_repository_has_no_update_or_delete() -> None:
    names = {n for n in dir(InMemoryFundRepository) if not n.startswith("_")}
    assert not {n for n in names if n.startswith(("update", "delete", "remove", "replace"))}


def test_fred_observation_conflicts() -> None:
    f, _ = fred()
    rows = run(f.fetch_vintages(MacroRequest(source_series_id="ZZGDP", vintages=True))).records
    repo = InMemoryFundRepository()
    assert {repo.record_observation(1, r) for r in rows} == {WriteOutcome.INSERTED}
    r = rows[0]
    assert repo.record_observation(1, r) is WriteOutcome.DUPLICATE
    assert repo.record_observation(1, r.model_copy(update={"value": Decimal("100.00")})) \
        is WriteOutcome.DUPLICATE  # fmt: skip
    other = r.model_copy(update={"value": Decimal("99"), "raw_value": "99"})
    assert repo.record_observation(1, other) is WriteOutcome.CONFLICT
    assert repo.record_observation(1, other) is WriteOutcome.DUPLICATE
    missing = r.model_copy(update={"value": None, "raw_value": "."})
    assert repo.record_observation(1, missing) is WriteOutcome.CONFLICT
    assert [c.observed_raw_value for c in repo.observation_conflicts] == ["99", "."]
