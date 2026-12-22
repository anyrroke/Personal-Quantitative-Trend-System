"""Persistence for historical market data: raw payloads, bars, corporate actions, quality.

Write order per batch: raw.payloads first (append-only) -> normalized rows carrying its
raw_ref_id. Bar upserts are idempotent: an identical re-delivery changes nothing; a vendor
revision updates the row (the DB trigger archives the old values in md.bar_revisions).
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, literal_column, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from pqp.core.enums import (
    CheckType,
    DataCategory,
    Interval,
    PriceAdjustment,
    QualityStatus,
    Severity,
)
from pqp.core.models import Bar, CorporateAction
from pqp.market_data.providers.base import ProviderHealth, RawEnvelope
from pqp.market_data.quality.adjusted import PrimaryState
from pqp.market_data.quality.base import QualityIssue
from pqp.market_data.quality.revisions import BarKey, StoredBar
from pqp.storage.locks import assert_xact_lock_held
from pqp.storage.models import dq, md, raw, ref

BAR_KEY = ("instrument_id", "source", "interval", "adjustment", "bar_start_ts")
BAR_VALUES = (
    "open",
    "high",
    "low",
    "close",
    "volume",
    "turnover",
    "vwap",
    "trade_count",
    "is_final",
)
# Postgres allows 65535 bind parameters per statement; bars have ~19 columns.
CHUNK = 2000


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def insert_raw(session: Session, envelope: RawEnvelope, instrument_id: int | None) -> int:
    body = (
        _canonical_json(envelope.payload_json)
        if envelope.payload_json is not None
        else envelope.payload_text or ""
    )
    row = raw.RawPayload(
        source=envelope.source,
        endpoint=envelope.endpoint,
        request_params=envelope.request_params,
        instrument_id=instrument_id,
        received_at=envelope.received_at,
        http_status=envelope.http_status,
        content_type=envelope.content_type,
        payload_json=envelope.payload_json,
        payload_text=envelope.payload_text,
        payload_sha256=hashlib.sha256(body.encode()).hexdigest(),
    )
    session.add(row)
    session.flush()
    return row.raw_id


@dataclass
class UpsertCounts:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0

    def __iadd__(self, other: "UpsertCounts") -> "UpsertCounts":
        self.inserted += other.inserted
        self.updated += other.updated
        self.unchanged += other.unchanged
        return self


def _bar_row(bar: Bar) -> dict[str, Any]:
    row = bar.model_dump(exclude={"raw_ref_id"})
    row["raw_ref_id"] = bar.raw_ref_id
    row["quality_status"] = QualityStatus.UNCHECKED
    return row


def upsert_bars(session: Session, bars: Sequence[Bar]) -> UpsertCounts:
    assert_xact_lock_held(session)
    counts = UpsertCounts()
    # Last delivery wins inside one call (duplicates are reported by quality checks).
    unique = {tuple(getattr(b, k) for k in BAR_KEY): b for b in bars}
    rows = [_bar_row(b) for b in unique.values()]
    table = md.Bar.__table__
    for i in range(0, len(rows), CHUNK):
        chunk = rows[i : i + CHUNK]
        stmt = insert(md.Bar).values(chunk)
        excluded = stmt.excluded
        changed = tuple_(*(table.c[c] for c in BAR_VALUES)).is_distinct_from(
            tuple_(*(excluded[c] for c in BAR_VALUES))
        )
        upsert: Any = stmt.on_conflict_do_update(
            index_elements=list(BAR_KEY),
            set_={
                **{c: excluded[c] for c in BAR_VALUES},
                "source_ts": excluded.source_ts,
                "received_at": excluded.received_at,
                "raw_ref_id": excluded.raw_ref_id,
                "session": excluded.session,
                "quality_status": QualityStatus.UNCHECKED.value,
                "quality_score": None,
            },
            where=changed,
        ).returning(literal_column("(xmax = 0)").label("inserted"))
        flags = [r.inserted for r in session.execute(upsert)]
        counts.inserted += sum(flags)
        counts.updated += len(flags) - sum(flags)
        counts.unchanged += len(chunk) - len(flags)
    return counts


def upsert_corporate_actions(session: Session, actions: Sequence[CorporateAction]) -> UpsertCounts:
    counts = UpsertCounts()
    if not actions:
        return counts
    table = ref.CorporateAction.__table__
    key = ("instrument_id", "source", "action_type", "ex_date")
    values = ("split_ratio", "cash_amount", "currency", "record_date", "pay_date", "announced_on")
    unique = {tuple(getattr(a, k) for k in key): a for a in actions}
    rows = [{**a.model_dump(), "quality_status": QualityStatus.UNCHECKED} for a in unique.values()]
    stmt = insert(ref.CorporateAction).values(rows)
    excluded = stmt.excluded
    changed = tuple_(*(table.c[c] for c in values)).is_distinct_from(
        tuple_(*(excluded[c] for c in values))
    )
    upsert: Any = stmt.on_conflict_do_update(
        index_elements=list(key),
        set_={
            **{c: excluded[c] for c in values},
            "details": excluded.details,
            "source_ts": excluded.source_ts,
            "received_at": excluded.received_at,
            "raw_ref_id": excluded.raw_ref_id,
        },
        where=changed,
    ).returning(literal_column("(xmax = 0)").label("inserted"))
    flags = [r.inserted for r in session.execute(upsert)]
    counts.inserted = sum(flags)
    counts.updated = len(flags) - sum(flags)
    counts.unchanged = len(rows) - len(flags)
    return counts


def latest_bar_start(
    session: Session,
    instrument_id: int,
    source: str,
    interval: Interval,
    adjustment: PriceAdjustment,
) -> datetime | None:
    """Incremental watermark derived from stored bars (until ops.ingestion_watermarks exists)."""
    return session.scalar(
        select(func.max(md.Bar.bar_start_ts)).where(
            md.Bar.instrument_id == instrument_id,
            md.Bar.source == source,
            md.Bar.interval == interval,
            md.Bar.adjustment == adjustment,
        )
    )


def load_bars(
    session: Session,
    instrument_id: int,
    source: str,
    interval: Interval,
    adjustment: PriceAdjustment,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Bar]:
    stmt = select(md.Bar).where(
        md.Bar.instrument_id == instrument_id,
        md.Bar.source == source,
        md.Bar.interval == interval,
        md.Bar.adjustment == adjustment,
    )
    if start is not None:
        stmt = stmt.where(md.Bar.bar_start_ts >= start)
    if end is not None:
        stmt = stmt.where(md.Bar.bar_start_ts < end)
    rows = session.scalars(stmt.order_by(md.Bar.bar_start_ts))
    return [
        Bar.model_validate({f: getattr(r, f) for f in Bar.model_fields}, from_attributes=False)
        for r in rows
    ]


def previous_bar(
    session: Session,
    instrument_id: int,
    source: str,
    interval: Interval,
    adjustment: PriceAdjustment,
    before: datetime,
) -> Bar | None:
    row = session.scalar(
        select(md.Bar)
        .where(
            md.Bar.instrument_id == instrument_id,
            md.Bar.source == source,
            md.Bar.interval == interval,
            md.Bar.adjustment == adjustment,
            md.Bar.bar_start_ts < before,
        )
        .order_by(md.Bar.bar_start_ts.desc())
        .limit(1)
    )
    if row is None:
        return None
    return Bar.model_validate({f: getattr(row, f) for f in Bar.model_fields})


def load_corporate_actions(
    session: Session, instrument_id: int, source: str
) -> list[CorporateAction]:
    rows = session.scalars(
        select(ref.CorporateAction)
        .where(
            ref.CorporateAction.instrument_id == instrument_id, ref.CorporateAction.source == source
        )
        .order_by(ref.CorporateAction.ex_date)
    )
    return [
        CorporateAction.model_validate({f: getattr(r, f) for f in CorporateAction.model_fields})
        for r in rows
    ]


def set_bar_quality(
    session: Session,
    key: tuple[int, str, Interval, PriceAdjustment],
    statuses: Mapping[datetime, tuple[QualityStatus, int | None]],
) -> None:
    """Bulk-set quality_status / quality_score for bars of one series (no value change, so
    no revision is created)."""
    assert_xact_lock_held(session)
    instrument_id, source, interval, adjustment = key
    by_value: dict[tuple[QualityStatus, int | None], list[datetime]] = {}
    for ts, value in statuses.items():
        by_value.setdefault(value, []).append(ts)
    for (status, score), stamps in by_value.items():
        for i in range(0, len(stamps), 5000):
            session.execute(
                update(md.Bar)
                .where(
                    and_(
                        md.Bar.instrument_id == instrument_id,
                        md.Bar.source == source,
                        md.Bar.interval == interval,
                        md.Bar.adjustment == adjustment,
                        md.Bar.bar_start_ts.in_(stamps[i : i + 5000]),
                    )
                )
                .values(quality_status=status, quality_score=score)
            )


def insert_quality_events(
    session: Session, issues: Iterable[QualityIssue], category: DataCategory
) -> int:
    rows = [
        {
            "check_type": i.check_type,
            "severity": i.severity,
            "data_category": category,
            "source": i.source,
            "instrument_id": i.instrument_id,
            "interval": i.interval,
            "affected_from": i.affected_from,
            "affected_to": i.affected_to,
            "record_ref": i.record_ref,
            "message": i.message,
            "details": i.details,
        }
        for i in issues
    ]
    for i in range(0, len(rows), CHUNK):
        session.execute(insert(dq.QualityEvent).values(rows[i : i + CHUNK]))
    return len(rows)


def insert_quality_score(
    session: Session,
    *,
    source: str,
    instrument_id: int,
    interval: Interval,
    window_start: datetime,
    window_end: datetime,
    score: int,
    components: dict[str, Any],
) -> None:
    session.add(
        dq.QualityScore(
            source=source,
            instrument_id=instrument_id,
            data_category=DataCategory.BAR,
            interval=interval,
            window_start=window_start,
            window_end=window_end,
            score=score,
            components=components,
        )
    )


def insert_provider_health(session: Session, health: ProviderHealth) -> None:
    for capability, state in health.capabilities.items():
        session.add(
            dq.ProviderStatus(
                source=health.source,
                capability=capability.value,
                state=state,
                checked_at=health.checked_at,
                latency_ms=health.latency_ms,
                message=health.message,
                details=health.details,
            )
        )


def record_failure(
    session: Session,
    *,
    source: str | None,
    instrument_id: int,
    interval: Interval,
    check_type: CheckType,
    message: str,
    details: dict[str, Any],
    severity: Severity = Severity.ERROR,
) -> None:
    insert_quality_events(
        session,
        [
            QualityIssue(
                check_type=check_type, severity=severity, message=message, source=source,
                instrument_id=instrument_id, interval=interval, details=details,
            )
        ],
        DataCategory.BAR,
    )  # fmt: skip


def _to_bar(row: md.Bar) -> Bar:
    return Bar.model_validate({f: getattr(row, f) for f in Bar.model_fields})


def load_stored_versions(session: Session, bars: Sequence[Bar]) -> dict[BarKey, StoredBar]:
    """Currently stored rows for the keys of `bars` (one query per series chunk)."""
    out: dict[BarKey, StoredBar] = {}
    series: dict[tuple[int, str, Interval, PriceAdjustment], list[datetime]] = {}
    for b in bars:
        series.setdefault((b.instrument_id, b.source, b.interval, b.adjustment), []).append(
            b.bar_start_ts
        )
    for (iid, source, interval, adjustment), stamps in series.items():
        for i in range(0, len(stamps), 5000):
            rows = session.scalars(
                select(md.Bar).where(
                    md.Bar.instrument_id == iid,
                    md.Bar.source == source,
                    md.Bar.interval == interval,
                    md.Bar.adjustment == adjustment,
                    md.Bar.bar_start_ts.in_(stamps[i : i + 5000]),
                )
            )
            for r in rows:
                key = (iid, source, interval, adjustment, r.bar_start_ts)
                out[key] = StoredBar(bar=_to_bar(r), raw_ref_id=r.raw_ref_id, revision=r.revision)
    return out


def load_history(
    session: Session,
    instrument_id: int,
    source: str,
    interval: Interval,
    adjustment: PriceAdjustment,
    before: datetime,
    limit: int = 260,
) -> list[Bar]:
    """The `limit` stored bars before `before`, oldest first (volatility context)."""
    rows = session.scalars(
        select(md.Bar)
        .where(
            md.Bar.instrument_id == instrument_id,
            md.Bar.source == source,
            md.Bar.interval == interval,
            md.Bar.adjustment == adjustment,
            md.Bar.bar_start_ts < before,
        )
        .order_by(md.Bar.bar_start_ts.desc())
        .limit(limit)
    )
    return [_to_bar(r) for r in reversed(list(rows))]


def load_primary_states(
    session: Session,
    instrument_id: int,
    source: str,
    interval: Interval,
    start: datetime | None = None,
    end: datetime | None = None,
) -> dict[datetime, PrimaryState]:
    """Close and quality status of the primary (SPLIT) bars, for adjusted-row inheritance."""
    stmt = select(md.Bar.bar_start_ts, md.Bar.close, md.Bar.quality_status).where(
        md.Bar.instrument_id == instrument_id,
        md.Bar.source == source,
        md.Bar.interval == interval,
        md.Bar.adjustment == PriceAdjustment.SPLIT,
    )
    if start is not None:
        stmt = stmt.where(md.Bar.bar_start_ts >= start)
    if end is not None:
        stmt = stmt.where(md.Bar.bar_start_ts < end)
    return {ts: PrimaryState(close, status) for ts, close, status in session.execute(stmt)}
