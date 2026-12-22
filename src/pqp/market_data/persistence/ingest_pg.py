"""PostgreSQL implementations of the Phase 3D-P contracts (2026-12-12).

Transactions: every state change of a task and its run record commit together; claims use
`FOR UPDATE SKIP LOCKED` (two workers never get the same task); completion re-checks the lease
under a row lock (a crashed / reclaimed worker can never commit late, nothing is committed
twice); reclaim writes the recovery record in the same transaction. History tables are
append-only (database triggers). Database errors are NOT swallowed: they propagate, so the
service layer reports DEPENDENCY_DOWN rather than empty or normal data."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, and_, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping

from pqp.core.enums import QualityStatus
from pqp.market_data.news.models import (
    AssociationBasis,
    NewsArticle,
    NewsTimeBasis,
    canonical_url,
    normalize_headline,
)
from pqp.market_data.news.store import REPRINT_WINDOW, AddResult
from pqp.market_data.realtime.events import HealthEvent
from pqp.market_data.realtime.task_store import (
    BACKOFF,
    FINAL,
    Claim,
    LeaseLost,
    RecoveryRecord,
    StoredTask,
    next_state_after,
)
from pqp.market_data.realtime.tasks import TaskState
from pqp.storage.ingest_models import (
    news_articles,
    provider_health_events,
    provider_health_snapshots,
    recovery_records,
    runs,
    tasks,
    watchdog_events,
)

RESTART_KIND = "RESTART_LEDGER"


def _utc(v: Any) -> Any:
    return v.astimezone(UTC) if isinstance(v, datetime) else v


def _task(m: RowMapping) -> StoredTask:
    m = {k: _utc(v) for k, v in m.items()}  # type: ignore[assignment]
    return StoredTask(
        m["task_id"],
        m["idempotency_key"],
        m["provider"],
        m["timeframe"],
        tuple(m["instruments"]),
        m["window_start"],
        m["window_end"],
        TaskState(m["state"]),
        m["attempts"],
        m["max_attempts"],
        m["lease_owner"],
        m["lease_expires_at"],
        m["next_attempt_at"],
        m["cancel_requested"],
        m["last_error"],
        m["created_by"],
        m["created_at"],
        m["updated_at"],
    )


class PgTaskStore:
    durable = True

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def submit(
        self, spec: Mapping[str, Any], *, created_by: str, max_attempts: int, now: datetime
    ) -> StoredTask:
        if not 1 <= max_attempts <= 10:
            raise ValueError("max_attempts must be 1..10")
        values = {
            "task_id": spec["task_id"],
            "idempotency_key": spec["idempotency_key"],
            "provider": spec["provider"],
            "timeframe": spec["timeframe"],
            "instruments": [dict(i) for i in spec["instruments"]],
            "window_start": spec.get("window_start"),
            "window_end": spec.get("window_end"),
            "state": TaskState.PENDING.value,
            "attempts": 0,
            "max_attempts": max_attempts,
            "next_attempt_at": now,
            "cancel_requested": False,
            "created_by": created_by,
            "created_at": now,
            "updated_at": now,
        }
        with self._e.begin() as c:
            active = (
                c.execute(
                    select(tasks).where(
                        tasks.c.idempotency_key == spec["idempotency_key"],
                        tasks.c.state.in_(("PENDING", "RUNNING")),
                    )
                )
                .mappings()
                .first()
            )
            if active is not None:
                return _task(active)
            exists = c.execute(
                select(tasks.c.task_id).where(tasks.c.task_id == spec["task_id"])
            ).first()
            if exists is not None:  # a finished task with the same id: a new run gets a new id
                values["task_id"] = f"{spec['task_id']}~{now.strftime('%Y%m%d%H%M%S%f')}"
            stmt = (
                pg_insert(tasks)
                .values(**values)
                .on_conflict_do_nothing(
                    index_elements=["idempotency_key"],
                    index_where=text("state IN ('PENDING','RUNNING')"),
                )
            )
            c.execute(stmt)
            row = (
                c.execute(
                    select(tasks).where(
                        tasks.c.idempotency_key == spec["idempotency_key"],
                        tasks.c.state.in_(("PENDING", "RUNNING")),
                    )
                )
                .mappings()
                .one()
            )
            return _task(row)

    def claim(
        self, worker_id: str, boot_id: str, now: datetime, lease: timedelta, limit: int = 1
    ) -> list[Claim]:
        out: list[Claim] = []
        with self._e.begin() as c:
            ids = [
                r[0]
                for r in c.execute(
                    select(tasks.c.task_id)
                    .where(
                        tasks.c.state == "PENDING",
                        tasks.c.cancel_requested.is_(False),
                        tasks.c.next_attempt_at <= now,
                    )
                    .order_by(tasks.c.next_attempt_at, tasks.c.created_at)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            ]
            for tid in ids:
                row = (
                    c.execute(
                        update(tasks)
                        .where(tasks.c.task_id == tid)
                        .values(
                            state="RUNNING",
                            attempts=tasks.c.attempts + 1,
                            lease_owner=worker_id,
                            lease_expires_at=now + lease,
                            updated_at=now,
                        )
                        .returning(*tasks.c)
                    )
                    .mappings()
                    .one()
                )
                t = _task(row)
                run_id = f"{tid}#{t.attempts}"
                c.execute(
                    insert(runs).values(
                        run_id=run_id,
                        task_id=tid,
                        attempt=t.attempts,
                        worker_id=worker_id,
                        boot_id=boot_id,
                        started_at=now,
                    )
                )
                out.append(Claim(t, run_id, t.attempts, worker_id))
        return out

    def _locked(self, c: Any, claim: Claim) -> StoredTask:
        row = (
            c.execute(select(tasks).where(tasks.c.task_id == claim.task.task_id).with_for_update())
            .mappings()
            .first()
        )
        if (
            row is None
            or row["state"] != "RUNNING"
            or row["lease_owner"] != claim.worker_id
            or row["attempts"] != claim.attempt
        ):
            raise LeaseLost(f"{claim.task.task_id}: lease not held by {claim.worker_id}")
        return _task(row)

    def renew(self, claim: Claim, now: datetime, lease: timedelta) -> bool:
        with self._e.begin() as c:
            try:
                t = self._locked(c, claim)
            except LeaseLost:
                return False
            c.execute(
                update(tasks)
                .where(tasks.c.task_id == t.task_id)
                .values(lease_expires_at=now + lease, updated_at=now)
            )
            return not t.cancel_requested

    def complete(
        self,
        claim: Claim,
        outcome: TaskState,
        now: datetime,
        *,
        summary: Mapping[str, Any] | None = None,
        error: str | None = None,
        retry_after: timedelta | None = None,
    ) -> StoredTask:
        with self._e.begin() as c:
            t = self._locked(c, claim)
            state, next_at = next_state_after(t, outcome, now, retry_after)
            done = c.execute(
                update(runs)
                .where(runs.c.run_id == claim.run_id, runs.c.outcome.is_(None))
                .values(
                    outcome=outcome.value,
                    finished_at=now,
                    fetch_summary=json.loads(json.dumps(dict(summary or {}), default=str)),
                    error_code=error,
                )
            ).rowcount
            if done != 1:
                raise LeaseLost(f"{claim.run_id}: run already finished")
            row = (
                c.execute(
                    update(tasks)
                    .where(tasks.c.task_id == t.task_id)
                    .values(
                        state=state.value,
                        lease_owner=None,
                        lease_expires_at=None,
                        next_attempt_at=next_at,
                        last_error=error,
                        updated_at=now,
                    )
                    .returning(*tasks.c)
                )
                .mappings()
                .one()
            )
            return _task(row)

    def request_cancel(self, task_id: str, now: datetime) -> StoredTask | None:
        with self._e.begin() as c:
            row = (
                c.execute(select(tasks).where(tasks.c.task_id == task_id).with_for_update())
                .mappings()
                .first()
            )
            if row is None:
                return None
            t = _task(row)
            if t.state in FINAL:
                return t
            new_state = "CANCELLED" if t.state is TaskState.PENDING else t.state.value
            row = (
                c.execute(
                    update(tasks)
                    .where(tasks.c.task_id == task_id)
                    .values(cancel_requested=True, state=new_state, updated_at=now)
                    .returning(*tasks.c)
                )
                .mappings()
                .one()
            )
            return _task(row)

    def reclaim_expired(
        self, boot_id: str, now: datetime, backoff: timedelta = BACKOFF
    ) -> list[RecoveryRecord]:
        out: list[RecoveryRecord] = []
        with self._e.begin() as c:
            rows = (
                c.execute(
                    select(tasks)
                    .where(tasks.c.state == "RUNNING", tasks.c.lease_expires_at < now)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for r in rows:
                t = _task(r)
                if t.cancel_requested:
                    state, action = TaskState.CANCELLED, "CANCELLED"
                elif t.attempts < t.max_attempts:
                    state, action = TaskState.PENDING, "RECLAIMED"
                else:
                    state, action = TaskState.FAILED, "FAILED_ABANDONED"
                c.execute(
                    update(runs)
                    .where(
                        runs.c.task_id == t.task_id,
                        runs.c.attempt == t.attempts,
                        runs.c.outcome.is_(None),
                    )
                    .values(outcome="ABANDONED", finished_at=now, error_code="lease expired")
                )
                c.execute(
                    update(tasks)
                    .where(tasks.c.task_id == t.task_id)
                    .values(
                        state=state.value,
                        lease_owner=None,
                        lease_expires_at=None,
                        next_attempt_at=now + backoff,
                        last_error="lease expired",
                        updated_at=now,
                    )
                )
                assert t.lease_expires_at is not None
                rec = RecoveryRecord(
                    t.task_id,
                    "RUNNING",
                    state.value,
                    action,
                    f"lease of {t.lease_owner} expired at {t.lease_expires_at.isoformat()}",
                    now,
                    boot_id,
                )
                c.execute(
                    insert(recovery_records).values(
                        boot_id=boot_id,
                        occurred_at=now,
                        task_id=t.task_id,
                        previous_state="RUNNING",
                        new_state=state.value,
                        action=action,
                        reason=rec.reason,
                    )
                )
                out.append(rec)
        return out

    def get(self, task_id: str) -> StoredTask | None:
        with self._e.connect() as c:
            row = c.execute(select(tasks).where(tasks.c.task_id == task_id)).mappings().first()
        return _task(row) if row else None

    def list_tasks(self, state: TaskState | None = None, limit: int = 100) -> list[StoredTask]:
        q = select(tasks).order_by(tasks.c.created_at).limit(limit)
        if state is not None:
            q = q.where(tasks.c.state == state.value)
        with self._e.connect() as c:
            return [_task(r) for r in c.execute(q).mappings()]

    def recovery_records(self, limit: int = 100) -> list[RecoveryRecord]:
        with self._e.connect() as c:
            rows = (
                c.execute(
                    select(recovery_records)
                    .order_by(recovery_records.c.record_id.desc())
                    .limit(limit)
                )
                .mappings()
                .all()
            )
        return [
            RecoveryRecord(
                r["task_id"],
                r["previous_state"],
                r["new_state"],
                r["action"],
                r["reason"],
                r["occurred_at"],
                r["boot_id"],
            )
            for r in reversed(rows)
        ]

    def runs_of(self, task_id: str) -> list[dict[str, Any]]:
        with self._e.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    select(runs).where(runs.c.task_id == task_id).order_by(runs.c.attempt)
                ).mappings()
            ]


class PgRestartLedger:
    """Restart counts that survive a process restart. A failed write RAISES (the supervisor then
    refuses to restart: fail closed)."""

    durable = True

    def __init__(self, engine: Engine, boot_id: str) -> None:
        self._e, self.boot_id = engine, boot_id

    def record_restart(self, subject: str, at: datetime, reason: str) -> None:
        with self._e.begin() as c:
            c.execute(
                insert(watchdog_events).values(
                    occurred_at=at,
                    kind=RESTART_KIND,
                    subject=subject,
                    severity="WARNING",
                    detail=reason[:500],
                    boot_id=self.boot_id,
                )
            )

    def count_since(self, subject: str, since: datetime) -> int:
        with self._e.connect() as c:
            return int(
                c.execute(
                    select(func.count())
                    .select_from(watchdog_events)
                    .where(
                        watchdog_events.c.kind == RESTART_KIND,
                        watchdog_events.c.subject == subject,
                        watchdog_events.c.occurred_at > since,
                    )
                ).scalar_one()
            )


class PgWatchdogAlerts:
    """Watchdog listener: every AlertEvent is persisted (append-only, traceable)."""

    def __init__(self, engine: Engine, boot_id: str) -> None:
        self._e, self.boot_id = engine, boot_id

    def __call__(self, alert: Any) -> None:
        with self._e.begin() as c:
            c.execute(
                insert(watchdog_events).values(
                    occurred_at=alert.at,
                    kind=alert.kind.value,
                    subject=alert.subject,
                    severity=alert.severity,
                    detail=alert.detail[:500],
                    boot_id=self.boot_id,
                )
            )


class PgHealthEventLog:
    """HealthEventSink: stores each connection fact once ((provider, origin, seq) unique)."""

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def publish_health(self, event: HealthEvent) -> bool:
        stmt = (
            pg_insert(provider_health_events)
            .values(provider=event.provider, origin=event.origin, seq=event.seq,
                    kind=event.kind.value, occurred_at=event.at, detail=event.detail)
            .on_conflict_do_nothing()
            .returning(provider_health_events.c.event_id)
        )  # fmt: skip
        with self._e.begin() as c:
            return c.execute(stmt).first() is not None


class PgHealthSnapshots:
    """Append-only health history. The CURRENT state is the latest snapshot only while it is
    valid (`valid_until`); afterwards it is UNKNOWN - an old HEALTHY is never current."""

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def write(self, assessment: Mapping[str, Any], now: datetime, valid_for: timedelta) -> None:
        with self._e.begin() as c:
            c.execute(
                insert(provider_health_snapshots).values(
                    provider=assessment["provider"],
                    observed_at=now,
                    valid_until=now + valid_for,
                    status=assessment["status"],
                    conditions=list(assessment["conditions"]),
                    metrics=json.loads(json.dumps(assessment.get("metrics", {}), default=str)),
                )
            )

    def current(self, provider: str, now: datetime) -> dict[str, Any]:
        with self._e.connect() as c:
            row = (
                c.execute(
                    select(provider_health_snapshots)
                    .where(provider_health_snapshots.c.provider == provider)
                    .order_by(provider_health_snapshots.c.observed_at.desc())
                    .limit(1)
                )
                .mappings()
                .first()
            )
        if row is None:
            return {"provider": provider, "status": "UNKNOWN", "reason": "no snapshot"}
        if row["valid_until"] <= now:
            return {
                "provider": provider,
                "status": "UNKNOWN",
                "reason": "SNAPSHOT_EXPIRED",
                "last_status": row["status"],
                "last_observed_at": row["observed_at"],
            }
        return {
            "provider": provider,
            "status": row["status"],
            "conditions": list(row["conditions"]),
            "observed_at": row["observed_at"],
        }

    def history(self, provider: str, limit: int = 100) -> list[dict[str, Any]]:
        with self._e.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    select(provider_health_snapshots)
                    .where(provider_health_snapshots.c.provider == provider)
                    .order_by(provider_health_snapshots.c.observed_at.desc())
                    .limit(limit)
                ).mappings()
            ]


def _article(r: RowMapping) -> NewsArticle:
    return NewsArticle(
        r["provider"],
        r["provider_article_id"],
        r["headline"],
        r["summary"],
        r["article_url"],
        r["source_name"],
        None,
        r["published_at"],
        r["updated_at"],
        r["fetched_at"],
        related_symbols=tuple(r["associations"]),
        sentiment=r["sentiment"],
        sentiment_label=r["sentiment_label"],
        sentiment_provider=r["sentiment_provider"],
        time_basis=NewsTimeBasis(r["time_basis"]),
        raw_metadata=r["raw_metadata"],
        content_hash=r["content_hash"],
        categories=tuple(r["categories"]),
        associations={k: AssociationBasis(v) for k, v in r["associations"].items()},
        quality=QualityStatus(r["quality"]),
        quality_flags=tuple(r["quality_flags"]),
        first_seen_at=r["first_seen_at"],
        cluster_id=r["cluster_id"],
        is_primary=r["is_primary"],
    )


class PgNewsStore:
    """NewsRepository on PostgreSQL - the same de-duplication rules as InMemoryNewsStore."""

    durable = True

    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def add_many(self, articles: Iterable[NewsArticle]) -> AddResult:
        added = updated = dup = linked = 0
        with self._e.begin() as c:
            for a in articles:
                old = (
                    c.execute(
                        select(news_articles)
                        .where(
                            news_articles.c.provider == a.provider,
                            news_articles.c.provider_article_id == a.provider_article_id,
                        )
                        .with_for_update()
                    )
                    .mappings()
                    .first()
                )
                if old is not None:
                    if a.updated_at is not None and (
                        old["updated_at"] is None or a.updated_at > old["updated_at"]
                    ):
                        c.execute(
                            update(news_articles)
                            .where(
                                news_articles.c.provider == a.provider,
                                news_articles.c.provider_article_id == a.provider_article_id,
                            )
                            .values(
                                **self._values(
                                    a, old["cluster_id"], old["is_primary"], old["first_seen_at"]
                                )
                            )
                        )
                        updated += 1
                    else:
                        dup += 1
                    continue
                cid = self._cluster_for(c, a)
                primary = cid is None
                if cid is None:
                    cid = f"{a.provider}:{a.provider_article_id}"
                    added += 1
                else:
                    linked += 1
                c.execute(
                    insert(news_articles).values(
                        **self._values(a, cid, primary, a.first_seen_at or a.fetched_at)
                    )
                )
        return AddResult(added, updated, dup, linked)

    @staticmethod
    def _values(a: NewsArticle, cid: str, primary: bool, first_seen: datetime) -> dict[str, Any]:
        return {
            "provider": a.provider,
            "provider_article_id": a.provider_article_id,
            "headline": a.headline,
            "summary": a.summary,
            "article_url": a.article_url,
            "canonical_url": canonical_url(a.article_url),
            "source_name": a.source_name,
            "published_at": a.published_at,
            "updated_at": a.updated_at,
            "fetched_at": a.fetched_at,
            "first_seen_at": first_seen,
            "time_basis": a.time_basis.value,
            "content_hash": a.content_hash,
            "title_key": normalize_headline(a.headline),
            "cluster_id": cid,
            "is_primary": primary,
            "categories": list(a.categories),
            "associations": {k: v.value for k, v in a.associations.items()},
            "sentiment": a.sentiment,
            "sentiment_label": a.sentiment_label,
            "sentiment_provider": a.sentiment_provider,
            "quality": a.quality.value,
            "quality_flags": list(a.quality_flags),
            "raw_metadata": json.loads(json.dumps(dict(a.raw_metadata), default=str)),
        }

    @staticmethod
    def _cluster_for(c: Any, a: NewsArticle) -> str | None:
        url = canonical_url(a.article_url)
        n = news_articles.c
        if url:
            row = c.execute(select(n.cluster_id).where(n.canonical_url == url).limit(1)).first()
            if row:
                return str(row[0])
        if a.content_hash:
            row = c.execute(
                select(n.cluster_id).where(n.content_hash == a.content_hash).limit(1)
            ).first()
            if row:
                return str(row[0])
        cond = [n.title_key == normalize_headline(a.headline)]
        if a.published_at is not None:
            cond.append(
                (n.published_at.is_(None))
                | (
                    n.published_at.between(
                        a.published_at - REPRINT_WINDOW, a.published_at + REPRINT_WINDOW
                    )
                )
            )
        row = c.execute(select(n.cluster_id).where(and_(*cond)).limit(1)).first()
        return str(row[0]) if row else None

    def latest(
        self,
        *,
        symbol: str | None = None,
        category: str | None = None,
        limit: int = 50,
        primary_only: bool = True,
    ) -> list[NewsArticle]:
        n = news_articles.c
        q = select(news_articles)
        if primary_only:
            q = q.where(n.is_primary.is_(True))
        if symbol:
            q = q.where(n.associations.has_key(symbol.upper()))
        if category:
            q = q.where(n.categories.any(category))
        q = q.order_by(n.published_at.desc().nulls_last(), n.fetched_at.desc()).limit(limit)
        with self._e.connect() as c:
            return [_article(r) for r in c.execute(q).mappings()]

    def cluster(self, cluster_id: str) -> list[NewsArticle]:
        with self._e.connect() as c:
            return [
                _article(r)
                for r in c.execute(
                    select(news_articles).where(news_articles.c.cluster_id == cluster_id)
                ).mappings()
            ]

    def __len__(self) -> int:
        with self._e.connect() as c:
            return int(c.execute(select(func.count()).select_from(news_articles)).scalar_one())


__all__ = [
    "PgHealthEventLog",
    "PgHealthSnapshots",
    "PgNewsStore",
    "PgRestartLedger",
    "PgTaskStore",
    "PgWatchdogAlerts",
]
