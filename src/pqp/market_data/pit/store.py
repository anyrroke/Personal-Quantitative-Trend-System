"""Point-in-time fact store with conflict handling and two time axes (P2 R1, rules pit-rules-v1).

Concepts
* Series key   (dataset, entity, field, period): what is being asked for.
* Logical fact key (series key, source_id): one source's statement about a series key.
* Fact record  (logical fact key, value, rank) with a deterministic `record_id`. Re-importing the
  same record is a duplicate; the same logical fact with a DIFFERENT value is a second record
  and a SAME_SOURCE conflict - both records are kept, nothing is overwritten or chosen.
* Publication events (append-only): every observed publication time of a logical fact. The
  effective publication time is the MAX of the events known at `known_at` (conservative: a
  later discovery of an earlier time never moves the adopted time earlier).
* Two time axes: `as_of` (market time - only data public by then) and `known_at` (system
  time - only records and events the system had recorded by then). Same inputs, same
  (as_of, known_at) and same rule versions give the same answer, whatever the insertion order.

Time rules: all instants are timezone-aware and compared in UTC at microsecond precision;
visibility is inclusive (published_at <= as_of). Derived publication times (SEC filing date ->
next 00:00 America/New_York, FRED vintage date -> next 00:00 America/Chicago) are produced by
the normalizers and flagged `exact=False` through their PublicationBasis.

Value identity (`fact-id-v2`): values are exact Decimals (binary floats are refused, NaN and
infinities are rejected). Before a record id is computed or values are compared, a value is
reduced to its canonical form - 460, 460.0, 460.00 and 4.6E+2 are one value, 0 and -0 are one
value - without any rounding, so values that differ in any digit stay different. Same-source and
cross-source comparisons both use the canonical value; each observation keeps its original
Decimal (and its text, `PitVersion.value_text`) as evidence. `fact-id-v1` (R1 before F-1)
hashed str(value), so equal numbers written differently got different record ids.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Hashable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Any

PIT_RULE_VERSION = "pit-rules-v1"
FACT_IDENTITY_VERSION = "fact-id-v2"
_PLAIN_EXPONENT_LIMIT = 64  # canonical values with a larger positive exponent stay in E-notation
SeriesKey = tuple[str, str, str, tuple[Hashable, ...]]  # dataset, entity, field, period
Key = SeriesKey  # backwards-compatible name
LogicalKey = tuple[SeriesKey, str]  # (series key, source_id)
NEVER = datetime.max.replace(tzinfo=UTC)


def _aware(ts: datetime, what: str) -> datetime:
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise ValueError(f"{what} must be timezone-aware, got naive {ts!r}")
    return ts.astimezone(UTC)


def canonical_value(value: Decimal | None) -> Decimal | None:
    """Exact canonical form of a fact value (no context, no rounding): trailing zeros removed,
    positive exponents written out (up to `_PLAIN_EXPONENT_LIMIT`), zero is unsigned 0."""
    if value is None:
        return None
    if not isinstance(value, Decimal):
        raise TypeError(f"fact values must be Decimal or None, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"fact value must be finite, got {value!r}")
    sign, digits, exponent = value.as_tuple()
    assert isinstance(exponent, int)
    coefficient = list(digits)
    while len(coefficient) > 1 and coefficient[-1] == 0:
        coefficient.pop()
        exponent += 1
    if coefficient == [0]:
        return Decimal(0)
    if 0 < exponent <= _PLAIN_EXPONENT_LIMIT:
        coefficient += [0] * exponent
        exponent = 0
    return Decimal((sign, tuple(coefficient), exponent))


def _value_identity(value: Decimal | None) -> str:
    """Text used in record ids: sign, significant digits and exponent of the canonical value."""
    c = canonical_value(value)
    if c is None:
        return "missing"
    sign, digits, exponent = c.as_tuple()
    assert isinstance(exponent, int)
    if c == 0:
        return "0E0"
    coefficient = "".join(map(str, digits)).rstrip("0")
    exponent += len(digits) - len(coefficient)
    return f"{'-' if sign else ''}{coefficient}E{exponent}"


def _digest(*parts: object) -> str:
    payload = json.dumps([str(p) for p in parts], separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()[:32]


class FilingRank(IntEnum):
    """Precedence among facts published at the SAME instant (higher wins)."""

    ORIGINAL = 0
    AMENDMENT = 1


class PublicationBasis(StrEnum):
    """Where a publication time comes from. Only EXACT / MANUAL_REVIEW are exact instants."""

    EXACT = "EXACT"
    ACCEPTANCE_CONSERVATIVE = "ACCEPTANCE_CONSERVATIVE"  # later of two time-zone readings
    FILING_DATE_END_OF_DAY = "FILING_DATE_END_OF_DAY"  # derived: next 00:00 New York
    FRED_VINTAGE_END_OF_DAY = "FRED_VINTAGE_END_OF_DAY"  # derived: next 00:00 St. Louis
    MANUAL_REVIEW = "MANUAL_REVIEW"
    UNSPECIFIED = "UNSPECIFIED"

    @property
    def exact(self) -> bool:
        return self in (PublicationBasis.EXACT, PublicationBasis.MANUAL_REVIEW)


class Mode(StrEnum):
    DEFAULT = "DEFAULT"  # conflicts are returned as PitConflict
    STRICT = "STRICT"  # conflicts raise PitConflictError


class ConflictKind(StrEnum):
    SAME_SOURCE = "SAME_SOURCE"  # one source, one logical fact, two values
    CROSS_SOURCE = "CROSS_SOURCE"  # several sources, same instant and rank, different values


@dataclass(frozen=True, slots=True)
class PitVersion:
    """One observation handed to the store (input unit; the store derives records/events)."""

    dataset: str
    entity: str
    field: str
    period: tuple[Hashable, ...]
    value: Decimal | None
    published_at: datetime | None
    retrieved_at: datetime  # = the system knowledge time of this observation
    source_id: str  # lineage only: never decides which fact wins
    vintage_date: date | None = None
    accepted_at: datetime | None = None
    payload: Any = None
    rank: int = FilingRank.ORIGINAL
    publication_basis: PublicationBasis = PublicationBasis.UNSPECIFIED
    publication_rule: str = "unspecified"
    publication_reason: str = ""

    def __post_init__(self) -> None:
        if self.published_at is not None:
            object.__setattr__(self, "published_at", _aware(self.published_at, "published_at"))
        object.__setattr__(self, "retrieved_at", _aware(self.retrieved_at, "retrieved_at"))
        canonical_value(self.value)  # refuses floats and non-finite values at the boundary

    @property
    def key(self) -> SeriesKey:
        return (self.dataset, self.entity, self.field, self.period)

    @property
    def logical_key(self) -> LogicalKey:
        return (self.key, self.source_id)

    @property
    def value_text(self) -> str | None:
        """The value exactly as observed (evidence; 460.0 stays "460.0")."""
        return None if self.value is None else str(self.value)

    @property
    def record_id(self) -> str:
        return _digest(FACT_IDENTITY_VERSION, self.key, self.source_id,
                       _value_identity(self.value), int(self.rank))  # fmt: skip


@dataclass(frozen=True, slots=True)
class FactRecord:
    record_id: str
    logical_key: LogicalKey
    value: Decimal | None  # canonical value (see canonical_value)
    rank: int
    observations: tuple[PitVersion, ...]  # every distinct observation, earliest knowledge first

    @property
    def source_id(self) -> str:
        return self.logical_key[1]

    @property
    def knowledge_time(self) -> datetime:
        return self.observations[0].retrieved_at

    @property
    def raw_values(self) -> tuple[str | None, ...]:
        """Original value text of every observation (e.g. "460" and "460.0")."""
        return tuple(o.value_text for o in self.observations)

    @property
    def version(self) -> PitVersion:  # the earliest observation (payload / lineage)
        return self.observations[0]

    def known_by(self, k: datetime) -> bool:
        return self.knowledge_time <= k


@dataclass(frozen=True, slots=True)
class PublicationEvent:
    """An observed publication time of a logical fact (append-only)."""

    event_id: str
    logical_key: LogicalKey
    record_id: str  # the fact record whose observation carried this time
    observed_published_at: datetime
    basis: PublicationBasis
    reason: str
    recorded_at: datetime  # system knowledge time of the event
    rule_version: str


@dataclass(frozen=True, slots=True)
class PublicationEventView:
    """An event replayed in recorded order with its effect on the adopted time."""

    event: PublicationEvent
    previous_published_at: datetime | None  # adopted time before the event
    new_published_at: datetime  # adopted time after the event
    effect: str  # INITIAL | LATER_ADOPTED | EARLIER_IGNORED | UNCHANGED


@dataclass(frozen=True, slots=True)
class ConflictRecord:
    conflict_id: str
    kind: ConflictKind
    logical_key: LogicalKey
    record_ids: tuple[str, ...]  # every conflicting record (sorted)
    recorded_at: datetime  # when the system could first know about the conflict


@dataclass(frozen=True, slots=True)
class Candidate:
    record_id: str
    source_id: str
    value: Decimal | None
    published_at: datetime
    knowledge_time: datetime


@dataclass(frozen=True, slots=True)
class PitValue:
    key: SeriesKey
    value: Decimal | None  # None: the source reported the value as missing
    published_at: datetime  # adopted (effective) publication time
    publication_basis: PublicationBasis
    rank: int
    sources: tuple[str, ...]  # every agreeing source, display order only
    record_ids: tuple[str, ...]
    known_at: datetime | None
    version: PitVersion  # representative observation (first source in display order)

    @property
    def published_at_exact(self) -> bool:
        return self.publication_basis.exact

    @property
    def period(self) -> tuple[Hashable, ...]:
        return self.key[3]

    @property
    def source_id(self) -> str:
        return self.sources[0]

    @property
    def payload(self) -> Any:
        return self.version.payload

    @property
    def vintage_date(self) -> date | None:
        return self.version.vintage_date

    @property
    def accepted_at(self) -> datetime | None:
        return self.version.accepted_at


@dataclass(frozen=True, slots=True)
class PitConflict:
    key: SeriesKey
    kind: ConflictKind
    published_at: datetime
    rank: int
    candidates: tuple[Candidate, ...]
    known_at: datetime | None
    value: None = None

    @property
    def period(self) -> tuple[Hashable, ...]:
        return self.key[3]

    @property
    def record_ids(self) -> tuple[str, ...]:
        return tuple(c.record_id for c in self.candidates)

    def describe(self) -> str:
        parts = ", ".join(f"{c.source_id}={c.value} [{c.record_id}]" for c in self.candidates)
        return f"{self.kind.value} conflict on {self.key}: {parts}"


class PitConflictError(Exception):
    def __init__(self, conflict: PitConflict) -> None:
        self.conflict = conflict
        super().__init__(conflict.describe())


PitResult = PitValue | PitConflict


@dataclass(frozen=True, slots=True)
class TimelineSegment:
    valid_from: datetime
    valid_to: datetime | None  # None = still current
    result: PitResult
    superseded: tuple[str, ...] = ()  # record ids outranked at the same instant (never effective)

    @property
    def version(self) -> PitResult:  # backwards-compatible name
        return self.result


@dataclass(frozen=True, slots=True)
class AddStats:
    added: int = 0  # new fact records
    duplicates: int = 0  # identical records (and identical publication observations)
    unknown_publication: int = 0  # new records without any publication time
    publication_events: int = 0  # new publication events (incl. initial ones)
    conflicts: int = 0  # new SAME_SOURCE conflicts


@dataclass(frozen=True, slots=True)
class PitRunParameters:
    """Everything needed to reproduce a PIT query / backtest input exactly."""

    as_of: datetime
    known_at: datetime | None
    data_fingerprint: str  # PointInTimeStore.fingerprint(known_at)
    transform_versions: tuple[str, ...]
    metric_map_version: str | None
    pit_rule_version: str = PIT_RULE_VERSION
    fact_identity_version: str = FACT_IDENTITY_VERSION


@dataclass
class PointInTimeStore:
    _records: dict[str, FactRecord] = field(default_factory=dict)
    _by_logical: dict[LogicalKey, set[str]] = field(default_factory=lambda: defaultdict(set))
    _by_series: dict[SeriesKey, set[LogicalKey]] = field(default_factory=lambda: defaultdict(set))
    _events: dict[str, PublicationEvent] = field(default_factory=dict)
    _events_by_logical: dict[LogicalKey, set[str]] = field(default_factory=lambda: defaultdict(set))

    # ---- ingestion (append-only) ------------------------------------------------------------

    def add(self, version: PitVersion) -> bool:
        """True if a new fact record was created. Never removes or replaces anything."""
        return self._add(version)[0]

    def _add(self, v: PitVersion) -> tuple[bool, bool, bool]:
        """(new record, new event, new conflict)."""
        rid = v.record_id
        existing = self._records.get(rid)
        conflicts_before = len(self._by_logical[v.logical_key]) > 1
        new_record = existing is None
        if existing is None:
            self._records[rid] = FactRecord(rid, v.logical_key, canonical_value(v.value),
                                            int(v.rank), (v,))  # fmt: skip
            self._by_logical[v.logical_key].add(rid)
            self._by_series[v.key].add(v.logical_key)
        else:  # keep every distinct observation (evidence is never dropped)
            sig = _obs_signature(v)
            if all(_obs_signature(o) != sig for o in existing.observations):
                obs = tuple(sorted((*existing.observations, v), key=_obs_order))
                self._records[rid] = FactRecord(rid, existing.logical_key, existing.value,
                                                existing.rank, obs)  # fmt: skip
        new_event = False
        if v.published_at is not None:
            eid = _digest(v.logical_key, v.published_at.isoformat(), v.publication_basis,
                          v.retrieved_at.isoformat())  # fmt: skip
            if eid not in self._events:
                self._events[eid] = PublicationEvent(
                    eid, v.logical_key, rid, v.published_at, v.publication_basis,
                    v.publication_reason, v.retrieved_at, v.publication_rule,
                )  # fmt: skip
                self._events_by_logical[v.logical_key].add(eid)
                new_event = True
        new_conflict = not conflicts_before and len(self._by_logical[v.logical_key]) > 1
        return new_record, new_event, new_conflict

    def add_many(self, versions: Iterable[PitVersion]) -> AddStats:
        added = dup = unknown = events = conflicts = 0
        for v in versions:
            rec, ev, conf = self._add(v)
            added += rec
            unknown += rec and v.published_at is None
            events += ev
            conflicts += conf
            dup += not rec and not ev
        return AddStats(added, dup, unknown, events, conflicts)

    # ---- inspection ---------------------------------------------------------------------------

    def keys(
        self, dataset: str | None = None, entity: str | None = None, field_: str | None = None
    ) -> list[SeriesKey]:
        return sorted(
            (k for k in self._by_series
             if (dataset is None or k[0] == dataset) and (entity is None or k[1] == entity)
             and (field_ is None or k[2] == field_)),
            key=lambda k: (k[0], k[1], k[2], tuple(str(p) for p in k[3])),
        )  # fmt: skip

    def records(self, key: SeriesKey, known_at: datetime | None = None) -> list[FactRecord]:
        """Records known at `known_at`, each showing only the observations known by then
        (a later re-observation - e.g. another text of the same value - stays invisible)."""
        k = NEVER if known_at is None else _aware(known_at, "known_at")
        out = [_known_view(self._records[r], k)
               for lk in self._by_series.get(key, ()) for r in self._by_logical[lk]
               if self._records[r].knowledge_time <= k]  # fmt: skip
        return sorted(out, key=lambda r: (r.source_id, r.record_id))

    def versions(self, key: SeriesKey) -> list[PitVersion]:
        """Every observation that introduced a record (display order, not precedence)."""
        return [r.version for r in self.records(key)]

    def conflicts(self, known_at: datetime | None = None) -> list[ConflictRecord]:
        """Registered SAME_SOURCE conflicts known at `known_at` (cross-source conflicts are
        evaluated per query because they depend on the adopted publication times)."""
        k = NEVER if known_at is None else _aware(known_at, "known_at")
        out = []
        for lk, rids in self._by_logical.items():
            known = sorted(r for r in rids if self._records[r].knowledge_time <= k)
            if len(known) > 1:
                times = sorted(self._records[r].knowledge_time for r in known)
                out.append(ConflictRecord(_digest(lk, *known), ConflictKind.SAME_SOURCE, lk,
                                          tuple(known), times[1]))  # fmt: skip
        return sorted(out, key=lambda c: c.conflict_id)

    def publication_history(
        self, logical_key: LogicalKey, known_at: datetime | None = None
    ) -> list[PublicationEventView]:
        """Events of one logical fact replayed in recorded order (deterministic)."""
        k = NEVER if known_at is None else _aware(known_at, "known_at")
        events = sorted((self._events[e] for e in self._events_by_logical.get(logical_key, ())
                         if self._events[e].recorded_at <= k),
                        key=lambda e: (e.recorded_at, e.observed_published_at,
                                       e.event_id))  # fmt: skip
        out: list[PublicationEventView] = []
        adopted: datetime | None = None
        for e in events:
            before = adopted
            adopted = (
                e.observed_published_at
                if adopted is None
                else max(adopted, e.observed_published_at)
            )
            if before is None:
                effect = "INITIAL"
            elif e.observed_published_at > before:
                effect = "LATER_ADOPTED"
            elif e.observed_published_at < before:
                effect = "EARLIER_IGNORED"
            else:
                effect = "UNCHANGED"
            out.append(PublicationEventView(e, before, adopted, effect))
        return out

    def _adopted(self, lk: LogicalKey, k: datetime) -> tuple[datetime, PublicationBasis] | None:
        best: PublicationEvent | None = None
        for eid in self._events_by_logical.get(lk, ()):
            e = self._events[eid]
            if e.recorded_at > k:
                continue
            if best is None or (e.observed_published_at, e.recorded_at, e.event_id) > (
                best.observed_published_at,
                best.recorded_at,
                best.event_id,
            ):
                best = e
        return None if best is None else (best.observed_published_at, best.basis)

    # ---- resolution ---------------------------------------------------------------------------

    def _candidates(self, key: SeriesKey, k: datetime) -> list[tuple[Any, ...]]:
        """(published, rank, basis, [records]) per logical fact known at k with a time."""
        out = []
        for lk in self._by_series.get(key, ()):
            recs = [self._records[r] for r in self._by_logical[lk]
                    if self._records[r].knowledge_time <= k]  # fmt: skip
            if not recs:
                continue
            adopted = self._adopted(lk, k)
            if adopted is None:
                continue  # publication unknown: never visible
            published, basis = adopted
            rank = max(r.rank for r in recs)
            out.append((published, rank, basis, sorted(recs, key=lambda r: r.record_id)))
        return out

    def _group_result(
        self, key: SeriesKey, group: list[tuple[Any, ...]], known_at: datetime | None
    ) -> PitResult:
        published, rank = group[0][0], group[0][1]
        cands = tuple(sorted(
            (Candidate(r.record_id, r.source_id, r.value, published, r.knowledge_time)
             for g in group for r in g[3]),
            key=lambda c: (c.source_id, c.record_id),
        ))  # fmt: skip
        same_source = any(len(g[3]) > 1 for g in group)
        if same_source:
            return PitConflict(key, ConflictKind.SAME_SOURCE, published, rank, cands, known_at)
        if len({c.value for c in cands}) > 1:
            return PitConflict(key, ConflictKind.CROSS_SOURCE, published, rank, cands, known_at)
        bases = sorted({g[2] for g in group}, key=lambda b: (not b.exact, b.value))
        first = min((r for g in group for r in g[3]), key=lambda r: (r.source_id, r.record_id))
        return PitValue(key, cands[0].value, published, bases[0], rank,
                        tuple(c.source_id for c in cands), tuple(c.record_id for c in cands),
                        known_at, first.version)  # fmt: skip

    def resolve(
        self,
        key: SeriesKey,
        as_of: datetime,
        known_at: datetime | None = None,
        mode: Mode = Mode.DEFAULT,
    ) -> PitResult | None:
        """What was public at `as_of`, using only what the system knew at `known_at`."""
        t = _aware(as_of, "as_of")
        k = NEVER if known_at is None else _aware(known_at, "known_at")
        visible = [c for c in self._candidates(key, k) if c[0] <= t]
        if not visible:
            return None
        top = max((c[0], c[1]) for c in visible)
        group = [c for c in visible if (c[0], c[1]) == top]
        result = self._group_result(key, group, known_at)
        if isinstance(result, PitConflict) and mode is Mode.STRICT:
            raise PitConflictError(result)
        return result

    def as_of(
        self, key: SeriesKey, as_of: datetime, known_at: datetime | None = None
    ) -> PitResult | None:
        """Alias of `resolve` in DEFAULT mode (kept for existing callers)."""
        return self.resolve(key, as_of, known_at)

    def timeline(self, key: SeriesKey, known_at: datetime | None = None) -> list[TimelineSegment]:
        """Effective segments: one per distinct adopted publication instant (highest rank at
        that instant wins; lower ranks are listed as superseded, never effective). Segments are
        contiguous, non-overlapping and of positive length."""
        k = NEVER if known_at is None else _aware(known_at, "known_at")
        by_time: dict[datetime, list[tuple[Any, ...]]] = defaultdict(list)
        for c in self._candidates(key, k):
            by_time[c[0]].append(c)
        instants = sorted(by_time)
        segments = []
        for i, instant in enumerate(instants):
            entries = by_time[instant]
            top_rank = max(e[1] for e in entries)
            group = [e for e in entries if e[1] == top_rank]
            superseded = tuple(
                sorted(r.record_id for e in entries if e[1] < top_rank for r in e[3])
            )
            segments.append(TimelineSegment(
                instant, instants[i + 1] if i + 1 < len(instants) else None,
                self._group_result(key, group, known_at), superseded,
            ))  # fmt: skip
        return segments

    def valid_to(self, version: PitVersion | PitValue) -> datetime | None:
        """End of the segment that starts at this observation's adopted time (compat)."""
        key = version.key
        for seg in self.timeline(key):
            if seg.valid_from == version.published_at:
                return seg.valid_to
        return None

    # ---- reproducibility ----------------------------------------------------------------------

    def fingerprint(self, known_at: datetime | None = None) -> str:
        """SHA-256 of every record and event known at `known_at` (order independent)."""
        k = NEVER if known_at is None else _aware(known_at, "known_at")
        rows = sorted(
            [f"R|{r.record_id}|{r.knowledge_time.isoformat()}" for r in self._records.values()
             if r.knowledge_time <= k]
            + [f"E|{e.event_id}" for e in self._events.values() if e.recorded_at <= k]
        )  # fmt: skip
        return hashlib.sha256("\n".join(rows).encode()).hexdigest()

    def run_parameters(
        self,
        as_of: datetime,
        known_at: datetime | None,
        transform_versions: tuple[str, ...],
        metric_map_version: str | None,
    ) -> PitRunParameters:
        return PitRunParameters(_aware(as_of, "as_of"),
                                None if known_at is None else _aware(known_at, "known_at"),
                                self.fingerprint(known_at), transform_versions,
                                metric_map_version)  # fmt: skip

    def __iter__(self) -> Iterator[PitVersion]:
        for r in sorted(self._records.values(), key=lambda r: r.record_id):
            yield r.version

    def __len__(self) -> int:
        return len(self._records)


def _known_view(record: FactRecord, k: datetime) -> FactRecord:
    if k == NEVER or record.observations[-1].retrieved_at <= k:
        return record
    known = tuple(o for o in record.observations if o.retrieved_at <= k)
    return FactRecord(record.record_id, record.logical_key, record.value, record.rank, known)


def _obs_signature(v: PitVersion) -> tuple[Any, ...]:
    return (v.retrieved_at, v.published_at, v.publication_basis, v.publication_rule, v.value_text)


def _obs_order(v: PitVersion) -> tuple[Any, ...]:
    return (v.retrieved_at, str(v.published_at), v.publication_basis.value, v.publication_rule,
            str(v.value_text))  # fmt: skip


def assert_no_lookahead(
    results: Iterable[PitResult | PitVersion | None],
    as_of: datetime,
    known_at: datetime | None = None,
) -> None:
    """Raise if anything handed to a historical computation was not public at `as_of` or
    (when given) not known to the system at `known_at`."""
    t = _aware(as_of, "as_of")
    k = None if known_at is None else _aware(known_at, "known_at")
    for r in results:
        if r is None:
            continue
        published = r.published_at
        if published is None or published > t:
            raise LookaheadError(f"{r.key} published {published} is after {t}")
        if (k is not None and isinstance(r, PitConflict)
                and any(c.knowledge_time > k for c in r.candidates)):  # fmt: skip
            raise LookaheadError(f"{r.key} uses knowledge recorded after {k}")
        if k is not None and isinstance(r, PitValue) and r.version.retrieved_at > k:
            raise LookaheadError(f"{r.key} uses knowledge recorded after {k}")


class LookaheadError(AssertionError):
    pass
