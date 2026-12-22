"""Persistence model of migration 0005 (proposal) and an in-memory repository that applies the
same unique keys and append-only rules (P2 R3).

Each row dataclass mirrors one proposed table column-for-column (static test against
docs/migrations/0005/upgrade.sql). `InMemoryFundRepository` behaves like the SQL writes of
revised plan section 3.3 - INSERT ... ON CONFLICT DO NOTHING on the unique keys, a new
publication event when the same filing is seen with another publication time, a conflict row
when the same fact key arrives with another value - and has no update / delete operation.
No database is touched: the real repository is written once 0004 and 0005 are approved and
applied (ORM models, privilege matrix and grants are deliberately not added before that, so
the frozen 0004 artefacts stay unchanged).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pqp.core.models.pit import MacroVintageValue, XbrlFact
from pqp.market_data.fundamentals.normalize import PUBLICATION_RULE, StandardFact
from pqp.market_data.pit.store import PublicationBasis, canonical_value

SEC_PUBLICATION_BASES = (
    PublicationBasis.ACCEPTANCE_CONSERVATIVE,
    PublicationBasis.FILING_DATE_END_OF_DAY,
    PublicationBasis.MANUAL_REVIEW,
)


class WriteOutcome(StrEnum):
    INSERTED = "INSERTED"
    DUPLICATE = "DUPLICATE"  # ON CONFLICT DO NOTHING
    CONFLICT = "CONFLICT"  # same fact key, different value -> fact_conflicts row


@dataclass(frozen=True, slots=True)
class XbrlFactRow:  # fund.xbrl_facts
    xbrl_fact_id: int
    fact_key: str
    cik: str
    instrument_id: int | None
    taxonomy: str
    tag: str
    unit: str
    value: Decimal
    period_start: date | None
    period_end: date
    fiscal_year: int | None
    fiscal_period: str | None
    form: str
    accession_no: str
    filed_on: date
    frame: str | None
    knowledge_time: datetime
    source: str
    source_ts: datetime
    received_at: datetime
    raw_ref_id: int | None


@dataclass(frozen=True, slots=True)
class FilingPublicationEventRow:  # fund.filing_publication_events
    event_id: int
    cik: str
    accession_no: str
    published_at: datetime
    accepted_at: datetime | None
    accepted_at_raw: str | None
    basis: PublicationBasis
    rule_version: str
    reason: str
    raw_ref_id: int | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class FactConflictRow:  # fund.fact_conflicts
    conflict_id: int
    fact_key: str
    observed_value: Decimal
    observed_raw_ref_id: int | None
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class StandardizedFactRow:  # fund.standardized_facts (directly reported values only)
    std_fact_id: int
    std_key: str
    xbrl_fact_id: int
    cik: str
    instrument_id: int | None
    metric: str
    period_kind: str
    period_start: date | None
    period_end: date
    fiscal_year: int | None
    fiscal_quarter: int | None
    value: Decimal
    unit: str
    currency: str | None
    alternates: tuple[str, ...]  # fact keys of the alternate candidates (jsonb array)
    transform_version: str
    metric_map_version: str
    knowledge_time: datetime


@dataclass(frozen=True, slots=True)
class ObservationConflictRow:  # macro.observation_conflicts
    conflict_id: int
    series_pk: int
    observation_date: date
    vintage_date: date
    observed_value: Decimal | None
    observed_raw_value: str | None
    raw_ref_id: int | None
    recorded_at: datetime


def _same(a: Decimal | None, b: Decimal | None) -> bool:
    """numeric equality as PostgreSQL compares it (460 = 460.0), NULL only equals NULL here."""
    return canonical_value(a) == canonical_value(b)


@dataclass
class InMemoryFundRepository:
    """Append-only, unique-key-faithful stand-in for the 0005 tables (tests / dry runs)."""

    xbrl_facts: dict[str, XbrlFactRow] = field(default_factory=dict)  # by fact_key
    publication_events: list[FilingPublicationEventRow] = field(default_factory=list)
    fact_conflicts: list[FactConflictRow] = field(default_factory=list)
    standardized: dict[tuple[int, str, str, str], StandardizedFactRow] = field(default_factory=dict)
    observations: dict[tuple[int, date, date], MacroVintageValue] = field(default_factory=dict)
    observation_conflicts: list[ObservationConflictRow] = field(default_factory=list)
    _next_id: int = 0

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    # ---- fund.xbrl_facts + fund.fact_conflicts --------------------------------------------

    def record_xbrl(self, fact: XbrlFact, raw_ref_id: int | None = None) -> WriteOutcome:
        existing = self.xbrl_facts.get(fact.fact_key)
        if existing is None:
            self.xbrl_facts[fact.fact_key] = XbrlFactRow(
                self._id(), fact.fact_key, fact.cik, None, fact.taxonomy, fact.tag, fact.unit,
                fact.value, fact.period_start, fact.period_end, fact.fiscal_year,
                fact.fiscal_period, fact.form, fact.accession_no, fact.filed_on, fact.frame,
                fact.knowledge_time, fact.source, fact.source_ts, fact.received_at, raw_ref_id,
            )  # fmt: skip
            return WriteOutcome.INSERTED
        if _same(existing.value, fact.value):
            return WriteOutcome.DUPLICATE
        # UNIQUE (fact_key, observed_value): a repeated conflicting observation is not re-added
        if any(c.fact_key == fact.fact_key and _same(c.observed_value, fact.value)
               for c in self.fact_conflicts):  # fmt: skip
            return WriteOutcome.DUPLICATE
        self.fact_conflicts.append(FactConflictRow(self._id(), fact.fact_key, fact.value,
                                                   raw_ref_id, fact.knowledge_time))  # fmt: skip
        return WriteOutcome.CONFLICT

    # ---- fund.filing_publication_events --------------------------------------------------

    def record_publication(
        self,
        fact: XbrlFact,
        recorded_at: datetime,
        *,
        basis: PublicationBasis | None = None,
        published_at: datetime | None = None,
        reason: str = "initial observation",
        raw_ref_id: int | None = None,
    ) -> WriteOutcome:
        """UNIQUE (accession_no, published_at, basis): one row per distinct observation of a
        filing's publication; a different time or basis is a new row, never an update."""
        basis = basis or (PublicationBasis.ACCEPTANCE_CONSERVATIVE if fact.accepted_at
                          else PublicationBasis.FILING_DATE_END_OF_DAY)  # fmt: skip
        if basis not in SEC_PUBLICATION_BASES:
            raise ValueError(f"basis {basis} is not allowed for SEC filings")
        published = published_at or fact.published_at
        key = (fact.accession_no, published, basis)
        if any((e.accession_no, e.published_at, e.basis) == key for e in self.publication_events):
            return WriteOutcome.DUPLICATE
        self.publication_events.append(FilingPublicationEventRow(
            self._id(), fact.cik, fact.accession_no, published, fact.accepted_at,
            fact.accepted_at_raw, basis, PUBLICATION_RULE, reason, raw_ref_id, recorded_at,
        ))  # fmt: skip
        return WriteOutcome.INSERTED

    def effective_publication(self, accession_no: str, known_at: datetime) -> datetime | None:
        """max(published_at) of the events recorded by `known_at` (revised plan 1.3)."""
        times = [e.published_at for e in self.publication_events
                 if e.accession_no == accession_no and e.recorded_at <= known_at]  # fmt: skip
        return max(times) if times else None

    # ---- fund.standardized_facts ----------------------------------------------------------

    def record_standardized(self, std: StandardFact) -> tuple[WriteOutcome, StandardizedFactRow]:
        """Requires the source fact (FK xbrl_fact_id NOT NULL); UNIQUE (xbrl_fact_id, metric,
        transform_version, metric_map_version) -> DO NOTHING on a repeat."""
        source = self.xbrl_facts.get(std.source_fact_key)
        if source is None:
            raise LookupError(f"source fact {std.source_fact_key} not recorded (FK violation)")
        key = (source.xbrl_fact_id, std.metric, std.transform_version, std.metric_map_version)
        if key in self.standardized:
            return WriteOutcome.DUPLICATE, self.standardized[key]
        row = StandardizedFactRow(
            self._id(), std.std_key, source.xbrl_fact_id, std.cik, None, std.metric,
            std.kind.value, std.period_start, std.period_end, std.fiscal_year,
            std.fiscal_quarter, std.value, std.unit, std.currency, std.alternate_fact_keys,
            std.transform_version, std.metric_map_version, std.retrieved_at,
        )  # fmt: skip
        self.standardized[key] = row
        return WriteOutcome.INSERTED, row

    def ingest_company(
        self, facts: Iterable[XbrlFact], standardized: Iterable[StandardFact], recorded_at: datetime
    ) -> dict[str, int]:
        """One company's unit: facts, one publication observation per filing, standardized."""
        counts: dict[str, int] = {}

        def bump(name: str) -> None:
            counts[name] = counts.get(name, 0) + 1

        for fact in facts:
            bump(f"xbrl_{self.record_xbrl(fact).value.lower()}")
            bump(f"event_{self.record_publication(fact, recorded_at).value.lower()}")
        for std in standardized:
            bump(f"std_{self.record_standardized(std)[0].value.lower()}")
        return counts

    # ---- macro.observations + macro.observation_conflicts --------------------------------

    def record_observation(self, series_pk: int, row: MacroVintageValue,
                           raw_ref_id: int | None = None) -> WriteOutcome:  # fmt: skip
        """PK (series_pk, observation_date, vintage_date); another value for the same vintage
        is registered in observation_conflicts (UNIQUE NULLS NOT DISTINCT incl. the value)."""
        key = (series_pk, row.observation_date, row.realtime_start)
        existing = self.observations.get(key)
        if existing is None:
            self.observations[key] = row
            return WriteOutcome.INSERTED
        if _same(existing.value, row.value):
            return WriteOutcome.DUPLICATE
        seen = [c for c in self.observation_conflicts
                if (c.series_pk, c.observation_date, c.vintage_date) == key]  # fmt: skip
        if any(_same(c.observed_value, row.value) for c in seen):
            return WriteOutcome.DUPLICATE
        self.observation_conflicts.append(ObservationConflictRow(
            self._id(), series_pk, row.observation_date, row.realtime_start, row.value,
            row.raw_value, raw_ref_id, row.knowledge_time,
        ))  # fmt: skip
        return WriteOutcome.CONFLICT
