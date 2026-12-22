"""Strategy data admission: the only sanctioned way for strategies and backtests to read bars.

md.* is never changed by admission. Each bar is classified from its stored quality status,
finality, lineage and any human review; the requested purpose decides which classes may be
used. Every load returns a manifest recording, for each instrument / basis / source /
status / decision, the bar times used or excluded and why.

Policy (approved Phase 3B-R1):
* VALID                         -> ADMITTED: formal signals and backtests
* SUSPECT + review CONFIRMED_REAL (with evidence) -> ADMITTED_REVIEWED
* SUSPECT (no or other review)  -> QUARANTINED: never in formal signals/backtests
* UNCHECKED                     -> QUARANTINED: never in formal signals/backtests
* INVALID or review CONFIRMED_ERROR -> REJECTED: never in any strategy calculation
* bar not final                 -> PROVISIONAL: only explicitly labelled intraday research
* no lineage (raw_ref_id NULL)  -> REJECTED
"""

import json
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from pqp.core.enums import (
    Admission,
    EvidenceType,
    Interval,
    PriceAdjustment,
    Purpose,
    QualityStatus,
    ReviewDecision,
)
from pqp.storage.models import md, ref

SEC_ACCESSION = re.compile(r"^[0-9]{10}-[0-9]{2}-[0-9]{6}$")


def validate_evidence(
    decision: "ReviewDecision",
    evidence: Mapping[str, Any],
    review_source: str,
    known_sources: frozenset[str] | None = None,
) -> list[str]:
    """Problems with a review's evidence; [] means acceptable. Mirrors dq.pqp_validate_review
    (migration 0004) so Python and the database judge evidence identically."""
    typed = decision in (ReviewDecision.CONFIRMED_REAL, ReviewDecision.CONFIRMED_ERROR)
    if not typed and not evidence:
        return []
    problems: list[str] = []
    etype = evidence.get("type")
    ref_ = evidence.get("reference")
    if etype not in set(EvidenceType):
        return [f"unknown or missing evidence type {etype!r}"]
    if not isinstance(ref_, str) or len(ref_.strip()) < 3 or len(ref_) > 500:
        problems.append("reference must be 3-500 characters")
    if etype == EvidenceType.MANUAL_NOTE and decision is not ReviewDecision.NEEDS_SECOND_SOURCE:
        problems.append(f"MANUAL_NOTE cannot support {decision.value}")
    if etype == EvidenceType.SECOND_SOURCE:
        source = evidence.get("source")
        if known_sources is not None and source not in known_sources:
            problems.append(f"unknown second source {source!r}")
        if source == review_source:
            problems.append("second source must differ from the reviewed source")
        observed = evidence.get("observed")
        if not isinstance(observed, Mapping) or not observed:
            problems.append('SECOND_SOURCE needs non-empty "observed" values')
    elif etype == EvidenceType.REGULATORY_FILING and not (
        isinstance(ref_, str) and SEC_ACCESSION.match(ref_)
    ):
        problems.append("REGULATORY_FILING reference must be an SEC accession number")
    elif etype == EvidenceType.PRESS_RELEASE and not (
        isinstance(ref_, str) and ref_.startswith("https://")
    ):
        problems.append("PRESS_RELEASE reference must be an https URL")
    return problems


@dataclass(frozen=True, slots=True)
class Review:
    decision: ReviewDecision
    reviewer: str
    reviewed_at: datetime
    evidence: Mapping[str, Any]
    note: str | None = None
    source: str = ""  # the reviewed data source (for SECOND_SOURCE checks)


STRATEGY_PURPOSES = frozenset(
    {Purpose.SIGNAL, Purpose.BACKTEST, Purpose.RESEARCH, Purpose.INTRADAY_RESEARCH}
)
FORMAL = frozenset({Admission.ADMITTED, Admission.ADMITTED_REVIEWED})
POLICY: Mapping[Purpose, frozenset[Admission]] = {
    Purpose.SIGNAL: FORMAL,
    Purpose.BACKTEST: FORMAL,
    Purpose.RESEARCH: FORMAL,  # + QUARANTINED only with include_quarantined=True
    Purpose.INTRADAY_RESEARCH: FORMAL | {Admission.PROVISIONAL},
    Purpose.DISPLAY: frozenset(Admission),
}


def classify(
    status: QualityStatus,
    *,
    is_final: bool,
    has_lineage: bool,
    review: Review | None = None,
) -> tuple[Admission, str]:
    """Admission class and the reason for it (independent of purpose)."""
    if not has_lineage:
        return Admission.REJECTED, "no lineage to a raw vendor payload"
    if status is QualityStatus.INVALID:
        return Admission.REJECTED, "quality status INVALID"
    if review is not None and review.decision is ReviewDecision.CONFIRMED_ERROR:
        return Admission.REJECTED, f"review by {review.reviewer}: confirmed data error"
    if not is_final:
        return Admission.PROVISIONAL, "bar not final (still forming)"
    if status is QualityStatus.VALID:
        return Admission.ADMITTED, "quality status VALID"
    if status is QualityStatus.UNCHECKED:
        return Admission.QUARANTINED, "never quality-checked (UNCHECKED)"
    # SUSPECT
    if review is not None and review.decision is ReviewDecision.CONFIRMED_REAL:
        problems = validate_evidence(review.decision, review.evidence, review.source)
        if problems:
            return Admission.QUARANTINED, f"SUSPECT; review evidence invalid: {problems[0]}"
        return Admission.ADMITTED_REVIEWED, f"SUSPECT confirmed real by {review.reviewer}"
    if review is not None:
        return Admission.QUARANTINED, f"SUSPECT; review {review.decision.value}"
    return Admission.QUARANTINED, "quality status SUSPECT, not reviewed"


def allowed(admission: Admission, purpose: Purpose, *, include_quarantined: bool = False) -> bool:
    permitted = set(POLICY[purpose])
    if include_quarantined and purpose in (Purpose.RESEARCH, Purpose.INTRADAY_RESEARCH):
        permitted.add(Admission.QUARANTINED)
    return admission in permitted


# ---- reviews ---------------------------------------------------------------------------------


class ReviewStore(Protocol):
    def reviews(
        self,
        instrument_id: int,
        source: str,
        interval: Interval,
        adjustment: PriceAdjustment,
        start: datetime | None,
        end: datetime | None,
    ) -> Mapping[datetime, Review]: ...


class NoReviews:
    """Until migration 0004 creates dq.reviews: nothing is reviewed, so SUSPECT stays out."""

    def reviews(self, *args: Any, **kwargs: Any) -> Mapping[datetime, Review]:
        return {}


class SqlReviewStore:
    """Reads dq.reviews (migration 0004). Latest review per bar wins."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def reviews(
        self,
        instrument_id: int,
        source: str,
        interval: Interval,
        adjustment: PriceAdjustment,
        start: datetime | None,
        end: datetime | None,
    ) -> Mapping[datetime, Review]:
        rows = self.session.execute(
            text(
                """
                SELECT b.bar_start_ts, r.decision, r.reviewer, r.reviewed_at, r.evidence, r.note
                FROM md.bars b
                JOIN LATERAL (
                    SELECT * FROM dq.reviews r
                    WHERE r.instrument_id = b.instrument_id AND r.source = b.source
                      AND r.interval = b.interval AND r.adjustment = b.adjustment
                      AND b.bar_start_ts BETWEEN r.bar_from AND r.bar_to
                    ORDER BY r.reviewed_at DESC, r.review_id DESC LIMIT 1
                ) r ON true
                WHERE b.instrument_id = :iid AND b.source = :src AND b.interval = :iv
                  AND b.adjustment = :adj
                  AND (CAST(:start AS timestamptz) IS NULL OR b.bar_start_ts >= :start)
                  AND (CAST(:end AS timestamptz) IS NULL OR b.bar_start_ts < :end)
                """
            ),
            {
                "iid": instrument_id,
                "src": source,
                "iv": interval.value,
                "adj": adjustment.value,
                "start": start,
                "end": end,
            },
        )
        return {
            ts: Review(ReviewDecision(dec), reviewer, at, evidence or {}, note, source=source)
            for ts, dec, reviewer, at, evidence, note in rows
        }


# ---- loading + manifest ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DataRequest:
    instrument_ids: tuple[int, ...]
    interval: Interval
    price_basis: PriceAdjustment  # mandatory: strategies must state the basis, never mix
    source: str  # explicit until the curated multi-source layer exists (Phase 3C)
    purpose: Purpose
    start: datetime | None = None
    end: datetime | None = None
    include_quarantined: bool = False

    def __post_init__(self) -> None:
        if self.include_quarantined and self.purpose not in (
            Purpose.RESEARCH,
            Purpose.INTRADAY_RESEARCH,
        ):
            raise ValueError("include_quarantined is only allowed for research purposes")


@dataclass(frozen=True, slots=True)
class AdmittedBar:
    instrument_id: int
    symbol: str
    bar_start_ts: datetime
    open: Any
    high: Any
    low: Any
    close: Any
    volume: Any
    price_basis: PriceAdjustment
    source: str
    collected_at: datetime
    quality_status: QualityStatus
    admission: Admission
    reason: str


@dataclass
class ManifestGroup:
    instrument_id: int
    symbol: str
    price_basis: str
    source: str
    quality_status: str
    admission: str
    reason: str
    used: bool
    count: int = 0
    first_bar: str | None = None
    last_bar: str | None = None
    bar_times: list[str] = field(default_factory=list)  # listed individually when excluded


@dataclass
class DataManifest:
    manifest_id: str
    created_at: str
    request: dict[str, Any]
    rule_note: str
    groups: list[ManifestGroup] = field(default_factory=list)

    @property
    def used_bars(self) -> int:
        return sum(g.count for g in self.groups if g.used)

    @property
    def excluded_bars(self) -> int:
        return sum(g.count for g in self.groups if not g.used)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "used_bars": self.used_bars, "excluded_bars": self.excluded_bars}

    def write(self, directory: Path) -> Path:
        """Persist as JSON (until dq.admission_manifests exists, migration 0004)."""
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"manifest-{self.manifest_id}.json"
        path.write_text(json.dumps(self.to_dict(), indent=2, default=str))
        return path


@dataclass
class AdmittedData:
    bars: list[AdmittedBar]
    manifest: DataManifest


def load_bars(
    session: Session,
    request: DataRequest,
    reviews: ReviewStore,
    *,
    now: datetime | None = None,
) -> AdmittedData:
    """Bars allowed for `request.purpose`, plus the manifest of everything considered."""
    manifest = DataManifest(
        manifest_id=str(uuid.uuid4()),
        created_at=(now or datetime.now(UTC)).isoformat(),
        request={
            k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in asdict(request).items()
        },
        rule_note="admission policy pqp.market_data.access (Phase 3B-R1)",
    )
    out: list[AdmittedBar] = []
    for iid in request.instrument_ids:
        symbol = session.scalar(
            select(ref.Instrument.canonical_symbol).where(ref.Instrument.instrument_id == iid)
        )
        stmt = select(md.Bar).where(
            md.Bar.instrument_id == iid,
            md.Bar.source == request.source,
            md.Bar.interval == request.interval,
            md.Bar.adjustment == request.price_basis,
        )
        if request.start is not None:
            stmt = stmt.where(md.Bar.bar_start_ts >= request.start)
        if request.end is not None:
            stmt = stmt.where(md.Bar.bar_start_ts < request.end)
        rows = list(session.scalars(stmt.order_by(md.Bar.bar_start_ts)))
        decided = reviews.reviews(
            iid, request.source, request.interval, request.price_basis, request.start, request.end
        )
        groups: dict[tuple[str, str, str, bool], ManifestGroup] = {}
        for r in rows:
            admission, reason = classify(
                r.quality_status,
                is_final=r.is_final,
                has_lineage=r.raw_ref_id is not None,
                review=decided.get(r.bar_start_ts),
            )
            use = allowed(
                admission, request.purpose, include_quarantined=request.include_quarantined
            )
            key = (r.quality_status.value, admission.value, reason, use)
            g = groups.get(key)
            if g is None:
                g = groups[key] = ManifestGroup(
                    instrument_id=iid,
                    symbol=symbol or "?",
                    price_basis=request.price_basis.value,
                    source=request.source,
                    quality_status=r.quality_status.value,
                    admission=admission.value,
                    reason=reason,
                    used=use,
                )
            stamp = r.bar_start_ts.isoformat()
            g.count += 1
            g.first_bar = g.first_bar or stamp
            g.last_bar = stamp
            if not use:
                g.bar_times.append(stamp)
            if use:
                out.append(
                    AdmittedBar(
                        instrument_id=iid,
                        symbol=symbol or "?",
                        bar_start_ts=r.bar_start_ts,
                        open=r.open,
                        high=r.high,
                        low=r.low,
                        close=r.close,
                        volume=r.volume,
                        price_basis=r.adjustment,
                        source=r.source,
                        collected_at=r.received_at,
                        quality_status=r.quality_status,
                        admission=admission,
                        reason=reason,
                    )
                )
        manifest.groups.extend(groups.values())
    return AdmittedData(bars=out, manifest=manifest)


def summarize(groups: Iterable[ManifestGroup]) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for g in groups:
        totals[f"{g.admission}{'' if g.used else ' (excluded)'}"] += g.count
    return dict(totals)


__all__ = [
    "Admission",
    "DataManifest",
    "DataRequest",
    "EvidenceType",
    "NoReviews",
    "Purpose",
    "Review",
    "ReviewDecision",
    "SqlReviewStore",
    "allowed",
    "classify",
    "load_bars",
    "validate_evidence",
]
