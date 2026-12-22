"""SEC XBRL facts -> standardized, versioned metric values (P2-1 / P2-4).

Transform `sec-standardize-v1` with metric map `sec-metric-map-v2`:
* a fact's period comes from its own start/end dates (never from the filing's fy/fp);
* within one filing and one period, the first candidate tag present wins; other candidates
  become alternates (never mixed);
* the same tag reported twice in one filing for one period with different values is a
  CONFLICT: both are excluded and reported;
* non-standard period lengths, unexpected units and negative share counts are excluded and
  reported - nothing is guessed or filled;
* every filing that reports a period is one version (comparatives in later filings and
  amendments included), so later restatements never overwrite earlier values.
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from pqp.core.financial_metrics import METRIC_MAP_VERSION, METRICS, UnitKind, tag_index
from pqp.core.fiscal import PeriodKind, classify_duration, fiscal_position, parse_fye
from pqp.core.models.pit import XbrlFact
from pqp.market_data.pit.store import FilingRank, PitVersion, PublicationBasis

TRANSFORM_VERSION = "sec-standardize-v1"
PUBLICATION_RULE = "sec-pub-v1"  # conservative acceptance reading / filing date end of day ET
DATASET = "sec_fact"
GroupKey = tuple[str, str, PeriodKind, date | None, date]  # accession, metric, kind, start, end


@dataclass(frozen=True, slots=True)
class StandardFact:
    cik: str
    metric: str
    kind: PeriodKind
    period_start: date | None
    period_end: date
    fiscal_year: int | None
    fiscal_quarter: int | None  # quarter closed by period_end (None for annual / unknown FYE)
    value: Decimal
    unit: str
    currency: str | None
    accession_no: str
    form: str
    is_amendment: bool
    filed_on: date
    accepted_at: datetime | None
    published_at: datetime
    retrieved_at: datetime
    taxonomy: str
    tag: str
    source_fact_key: str  # XbrlFact.fact_key of the reported fact (fund.xbrl_facts.fact_key)
    alternates: tuple[str, ...] = ()  # other candidate tags present in the same filing
    alternate_fact_keys: tuple[str, ...] = ()  # their fact keys (standardized_facts.alternates)
    derivation: str = "reported"
    transform_version: str = TRANSFORM_VERSION
    metric_map_version: str = METRIC_MAP_VERSION
    xbrl_fact_id: int | None = None  # database id, known only after a repository write

    @property
    def std_key(self) -> str:
        """Deterministic identity of this standardized row (fund.standardized_facts.std_key):
        sha256(source_fact_key | metric | transform_version | metric_map_version)."""
        parts = (self.source_fact_key, self.metric, self.transform_version,
                 self.metric_map_version)  # fmt: skip
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass
class Standardization:
    facts: list[StandardFact] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    counts: Counter[str] = field(default_factory=Counter)

    def versions(self) -> list[PitVersion]:
        return [to_version(f) for f in self.facts]


def _unit_ok(unit: str, kind: UnitKind) -> tuple[bool, str | None]:
    if kind is UnitKind.SHARES:
        return unit == "shares", None
    if kind is UnitKind.PER_SHARE:
        cur = unit.split("/")[0]
        return unit.endswith("/shares") and len(cur) == 3 and cur.isupper(), cur
    return len(unit) == 3 and unit.isupper(), unit


def standardize(facts: Iterable[XbrlFact], fiscal_year_end: str | None) -> Standardization:
    out = Standardization()
    fye = parse_fye(fiscal_year_end)
    if fye is None:
        out.issues.append(f"fiscal year end {fiscal_year_end!r} unknown: fiscal labels omitted")
    index = tag_index()
    groups: dict[GroupKey, list[tuple[int, XbrlFact]]] = defaultdict(list)
    for fact in facts:
        out.counts["facts"] += 1
        hit = index.get((fact.taxonomy, fact.tag))
        if hit is None:
            continue
        metric, priority = hit
        out.counts["mapped"] += 1
        definition = METRICS[metric]
        kind = classify_duration(fact.period_start, fact.period_end)
        if kind is PeriodKind.OTHER:
            out.counts["nonstandard_period"] += 1
            out.issues.append(
                f"{fact.accession_no} {fact.tag} {fact.period_start}..{fact.period_end}: "
                "non-standard period length, excluded"
            )
            continue
        if (kind is PeriodKind.INSTANT) != (definition.kind.value == "INSTANT"):
            out.counts["kind_mismatch"] += 1
            out.issues.append(f"{fact.accession_no} {fact.tag}: {kind} value for {metric}")
            continue
        ok, _ = _unit_ok(fact.unit, definition.unit_kind)
        if not ok:
            out.counts["unit_mismatch"] += 1
            out.issues.append(f"{fact.accession_no} {fact.tag}: unexpected unit {fact.unit!r}")
            continue
        if definition.unit_kind is UnitKind.SHARES and fact.value < 0:
            out.counts["negative_shares"] += 1
            out.issues.append(f"{fact.accession_no} {fact.tag}: negative share count")
            continue
        key = (fact.accession_no, metric, kind, fact.period_start, fact.period_end)
        groups[key].append((priority, fact))

    for (accn, metric, kind, start, end), members in sorted(
        groups.items(), key=lambda i: str(i[0])
    ):
        members.sort(key=lambda pf: (pf[0], pf[1].tag))
        best_priority = members[0][0]
        best = [f for p, f in members if p == best_priority]
        values = {f.value for f in best}
        if len(values) > 1:
            out.counts["conflict"] += 1
            out.issues.append(
                f"{accn} {metric} {start}..{end}: tag {best[0].tag} reported with different "
                f"values {sorted(values)}; excluded"
            )
            continue
        fact = best[0]
        others = [f for p, f in members if p != best_priority]
        alternates = tuple(sorted({f.tag for f in others}))
        alternate_keys = tuple(sorted({f.fact_key for f in others}))
        _, currency = _unit_ok(fact.unit, METRICS[metric].unit_kind)
        fy = fq = None
        if fye is not None:
            pos = fiscal_position(end, fye)
            fy = pos.fiscal_year
            fq = None if kind is PeriodKind.ANNUAL else pos.quarter
        out.counts["versions"] += 1
        out.counts["amendment_versions"] += fact.is_amendment
        out.counts["date_only_publication"] += fact.accepted_at is None
        out.facts.append(
            StandardFact(
                cik=fact.cik,
                metric=metric,
                kind=kind,
                period_start=start,
                period_end=end,
                fiscal_year=fy,
                fiscal_quarter=fq,
                value=fact.value,
                unit=fact.unit,
                currency=currency,
                accession_no=accn,
                form=fact.form,
                is_amendment=fact.is_amendment,
                filed_on=fact.filed_on,
                accepted_at=fact.accepted_at,
                published_at=fact.published_at,
                retrieved_at=fact.knowledge_time,
                taxonomy=fact.taxonomy,
                tag=fact.tag,
                source_fact_key=fact.fact_key,
                alternates=alternates,
                alternate_fact_keys=alternate_keys,
            )
        )
    return out


def to_version(f: StandardFact) -> PitVersion:
    return PitVersion(
        dataset=DATASET,
        entity=f.cik,
        field=f.metric,
        period=(f.kind.value, f.period_start, f.period_end),
        value=f.value,
        published_at=f.published_at,
        retrieved_at=f.retrieved_at,
        source_id=f"{f.accession_no}#{f.taxonomy}:{f.tag}",
        accepted_at=f.accepted_at,
        payload=f,
        rank=FilingRank.AMENDMENT if f.is_amendment else FilingRank.ORIGINAL,
        publication_basis=PublicationBasis.ACCEPTANCE_CONSERVATIVE
        if f.accepted_at is not None
        else PublicationBasis.FILING_DATE_END_OF_DAY,
        publication_rule=PUBLICATION_RULE,
        publication_reason="initial observation",
    )
