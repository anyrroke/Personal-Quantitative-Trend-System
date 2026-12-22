"""Whole-history quality maintenance for adjusted-close (SPLIT_DIVIDEND) rows.

* `adjusted_status_plan`   - READ-ONLY dry run (what statuses rows would inherit).
* `apply_adjusted_statuses` - the ONLY way to write those statuses. It owns its transaction:
      try-lock MD_BARS_WRITE_LOCK -> compute plan -> exact count check against the caller's
      expected numbers -> in-transaction snapshot (rows + SHA-256) -> batched UPDATEs with
      per-batch row-count check -> same-transaction re-plan must show 0 pending changes ->
      invariants (prices, volumes, primary bars, raw payloads, revisions) unchanged ->
      audit row in dq.maintenance_runs -> COMMIT. Any failure rolls everything back.
* `rollback_adjusted_statuses` - restores status, score AND updated_at from a snapshot,
      after verifying its SHA-256, row count, uniqueness and an exact 1:1 key match.

Requires the dq.maintenance_runs / dq.status_snapshot_rows tables of migration 0004.
"""

import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, select, text
from sqlalchemy.orm import Session

from pqp.calendar import ExchangeCalendar, get_calendar
from pqp.core.enums import Interval, PriceAdjustment, QualityStatus
from pqp.core.errors import PQPError
from pqp.market_data.history import store
from pqp.market_data.quality.adjusted import AdjustedDecision, adjusted_statuses
from pqp.market_data.quality.rules import ACTIVE_BAR_RULES
from pqp.storage.locks import MD_BARS_WRITE_LOCK, acquire_xact_lock, assert_xact_lock_held
from pqp.storage.models import md

ADJ = PriceAdjustment.SPLIT_DIVIDEND.value
BATCH = 5000
KEY_COLS = "instrument_id, source, interval, adjustment, bar_start_ts"
_TS = "to_char({c} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"
# Canonical text of one status row; identical for md.bars and dq.status_snapshot_rows.
STATUS_ROW_TEXT = (
    "concat_ws('|', instrument_id, source, interval, adjustment, "
    + _TS.format(c="bar_start_ts")
    + ", quality_status, coalesce(quality_score::text, ''), "
    + _TS.format(c="updated_at")
    + ")"
)


class MaintenanceError(PQPError):
    """A maintenance safety check failed; the transaction has been rolled back."""


# ---- planning (read-only) ------------------------------------------------------------------


@dataclass
class AdjustedPlan:
    rows: int = 0
    current: Counter[str] = field(default_factory=Counter)
    planned: Counter[str] = field(default_factory=Counter)
    transitions: Counter[str] = field(default_factory=Counter)  # "OLD->NEW"
    reasons: Counter[str] = field(default_factory=Counter)
    series: int = 0
    samples: list[dict[str, str]] = field(default_factory=list)  # non-VALID examples

    @property
    def pending_changes(self) -> int:
        return sum(n for k, n in self.transitions.items() if k.split("->")[0] != k.split("->")[1])


SeriesKey = tuple[int, str]  # (instrument_id, interval)


def _reason_key(d: AdjustedDecision) -> str:
    if not d.reasons:
        return "valid: primary VALID and adjustment checks passed"
    text_ = d.reasons[0]
    for prefix in ("adjustment factor rose", "adjustment factor decreased", "adjustment factor"):
        if text_.startswith(prefix):
            return prefix
    return text_


def _compute(
    session: Session, source: str, calendar: ExchangeCalendar, max_samples: int = 25
) -> tuple[AdjustedPlan, dict[SeriesKey, dict[datetime, AdjustedDecision]]]:
    plan = AdjustedPlan()
    all_decisions: dict[SeriesKey, dict[datetime, AdjustedDecision]] = {}
    series = session.execute(
        select(md.Bar.instrument_id, md.Bar.interval)
        .where(md.Bar.source == source, md.Bar.adjustment == PriceAdjustment.SPLIT_DIVIDEND)
        .distinct()
    ).all()
    for instrument_id, interval in sorted(series):
        plan.series += 1
        rows = list(
            session.scalars(
                select(md.Bar)
                .where(
                    md.Bar.instrument_id == instrument_id,
                    md.Bar.source == source,
                    md.Bar.interval == interval,
                    md.Bar.adjustment == PriceAdjustment.SPLIT_DIVIDEND,
                )
                .order_by(md.Bar.bar_start_ts)
            )
        )
        current = {r.bar_start_ts: r.quality_status for r in rows}
        primary = store.load_primary_states(session, instrument_id, source, Interval(interval))
        actions = store.load_corporate_actions(session, instrument_id, source)
        decisions = adjusted_statuses(
            primary, [store._to_bar(r) for r in rows], actions, Interval(interval), calendar
        )
        all_decisions[(instrument_id, interval)] = decisions
        for ts, d in decisions.items():
            plan.rows += 1
            old = current[ts].value
            plan.current[old] += 1
            plan.planned[d.status.value] += 1
            plan.transitions[f"{old}->{d.status.value}"] += 1
            plan.reasons[_reason_key(d)] += 1
            if d.status is not QualityStatus.VALID and len(plan.samples) < max_samples:
                plan.samples.append({
                    "instrument_id": str(instrument_id), "interval": interval,
                    "bar_start_ts": ts.isoformat(), "status": d.status.value,
                    "reason": "; ".join(d.reasons),
                })  # fmt: skip
    return plan, all_decisions


def adjusted_status_plan(
    session: Session,
    *,
    source: str = "yfinance",
    calendar: ExchangeCalendar | None = None,
    max_samples: int = 25,
) -> AdjustedPlan:
    """DRY RUN: never writes. Use apply_adjusted_statuses for an approved change."""
    return _compute(session, source, calendar or get_calendar(), max_samples)[0]


# ---- digests and invariants ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Digest:
    rows: int
    distinct_keys: int
    sha256: str


def _digest(conn: Connection, relation: str, where: str, params: dict[str, Any]) -> Digest:
    row = conn.execute(
        text(
            f"SELECT count(*), count(DISTINCT ({KEY_COLS})), "
            f"encode(sha256(convert_to(coalesce(string_agg({STATUS_ROW_TEXT}, E'\\n' "
            f"ORDER BY {KEY_COLS}), ''), 'UTF8')), 'hex') FROM {relation} WHERE {where}"
        ),
        params,
    ).one()
    return Digest(int(row[0]), int(row[1]), str(row[2]))


def live_digest(conn: Connection, source: str) -> Digest:
    return _digest(
        conn, "md.bars", "source = :src AND adjustment = :adj", {"src": source, "adj": ADJ}
    )


def snapshot_digest_live_rows(session: Session, source: str = "yfinance") -> Digest:
    """Digest of the live adjusted rows through an ORM session (read-only helper)."""
    return live_digest(session.connection(), source)


def snapshot_digest(conn: Connection, run_id: uuid.UUID) -> Digest:
    return _digest(conn, "dq.status_snapshot_rows", "run_id = :run", {"run": run_id})


def invariants(conn: Connection, source: str) -> dict[str, Any]:
    """Fingerprint of everything maintenance must NOT change."""
    q = {
        # adjusted rows, every column except quality_status / quality_score / updated_at
        "adjusted_protected": f"""
            SELECT count(*), encode(sha256(convert_to(coalesce(string_agg(concat_ws('|',
                {KEY_COLS}, session, is_final, revision, open, high, low, close, volume, turnover,
                vwap, trade_count, source_ts, received_at, ingested_at, raw_ref_id),
                E'\\n' ORDER BY {KEY_COLS}), ''), 'UTF8')), 'hex')
            FROM md.bars WHERE source = :src AND adjustment = :adj""",
        # every other md.bars row, all columns
        "other_bars": """
            SELECT count(*), coalesce(sum(hashtextextended(b::text, 0)), 0)
            FROM md.bars b WHERE NOT (source = :src AND adjustment = :adj)""",
        "bar_revisions": """
            SELECT count(*), coalesce(sum(hashtextextended(r::text, 0)), 0)
            FROM md.bar_revisions r""",
        "raw_payloads": """
            SELECT count(*), coalesce(max(raw_id), 0),
                   coalesce(sum(hashtextextended(payload_sha256, 0)), 0)
            FROM raw.payloads""",
    }
    return {
        name: [str(v) for v in conn.execute(text(sql), {"src": source, "adj": ADJ}).one()]
        for name, sql in q.items()
    }


# ---- apply ----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExpectedCounts:
    """Numbers the operator approved from the dry run. All must match exactly."""

    total: int
    valid: int
    suspect: int
    invalid: int
    unchecked: int

    def mismatches(self, plan: AdjustedPlan) -> list[str]:
        observed = {
            "total": plan.rows,
            "valid": plan.planned[QualityStatus.VALID.value],
            "suspect": plan.planned[QualityStatus.SUSPECT.value],
            "invalid": plan.planned[QualityStatus.INVALID.value],
            "unchecked": plan.planned[QualityStatus.UNCHECKED.value],
        }
        return [f"{k}: expected {getattr(self, k)}, planned {v}" for k, v in observed.items()
                if getattr(self, k) != v]  # fmt: skip


@dataclass
class MaintenanceResult:
    run_id: uuid.UUID
    operation: str
    rows: int
    snapshot_sha256: str
    planned: dict[str, int]
    transitions: dict[str, int]
    updated_rows: int


def _require_tables(conn: Connection) -> None:
    missing = [
        t for t in ("dq.maintenance_runs", "dq.status_snapshot_rows")
        if conn.execute(text("SELECT to_regclass(:t)"), {"t": t}).scalar_one() is None
    ]  # fmt: skip
    if missing:
        raise MaintenanceError(f"migration 0004 not applied (missing {missing})")


def _require_owner(conn: Connection) -> None:
    """Maintenance runs only on the owner connection (MIGRATION_DATABASE_URL): rollback needs
    ALTER TABLE md.bars, and the audit tables are not writable by the runtime role."""
    owns = conn.execute(
        text(
            "SELECT pg_catalog.pg_has_role(session_user, c.relowner, 'MEMBER') "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'md' AND c.relname = 'bars' AND c.relkind = 'r'"
        )
    ).scalar_one_or_none()
    if not owns:
        raise MaintenanceError(
            "maintenance must run as the owner of md.bars (use MIGRATION_DATABASE_URL)"
        )


def _write_decisions(
    session: Session, source: str, decisions: dict[SeriesKey, dict[datetime, AdjustedDecision]]
) -> int:
    """UPDATE only SPLIT_DIVIDEND quality_status/quality_score; every batch must hit exactly
    the rows it targets."""
    assert_xact_lock_held(session)
    updated = 0
    for (instrument_id, interval), by_ts in decisions.items():
        groups: dict[tuple[str, int | None], list[datetime]] = {}
        for ts, d in by_ts.items():
            groups.setdefault((d.status.value, d.score), []).append(ts)
        for (status, score), stamps in groups.items():
            for i in range(0, len(stamps), BATCH):
                chunk = stamps[i : i + BATCH]
                result = session.execute(
                    text(
                        "UPDATE md.bars SET quality_status = :st, quality_score = :sc "
                        "WHERE source = :src AND adjustment = :adj AND instrument_id = :iid "
                        "AND interval = :iv AND bar_start_ts = ANY(:ts)"
                    ),
                    {
                        "st": status,
                        "sc": score,
                        "src": source,
                        "adj": ADJ,
                        "iid": instrument_id,
                        "iv": interval,
                        "ts": chunk,
                    },
                )
                if result.rowcount != len(chunk):  # type: ignore[attr-defined]
                    raise MaintenanceError(
                        f"batch row count mismatch for {instrument_id}/{interval}: expected "
                        f"{len(chunk)}, updated {result.rowcount}"  # type: ignore[attr-defined]
                    )
                updated += len(chunk)
    return updated


def apply_adjusted_statuses(
    engine: Engine,
    expected: ExpectedCounts,
    *,
    operator: str,
    reason: str,
    source: str = "yfinance",
    calendar: ExchangeCalendar | None = None,
    _before_commit: Callable[[Connection], None] | None = None,  # test hook
) -> MaintenanceResult:
    """The single, guarded entry point for writing adjusted-row statuses (see module doc)."""
    if not operator.strip() or not reason.strip():
        raise MaintenanceError("operator and reason are required")
    calendar = calendar or get_calendar()
    run_id = uuid.uuid4()
    with engine.connect() as conn, conn.begin():  # explicit transaction boundary
        acquire_xact_lock(conn, MD_BARS_WRITE_LOCK, wait=False)
        _require_owner(conn)
        _require_tables(conn)
        session = Session(bind=conn)
        before = invariants(conn, source)

        plan, decisions = _compute(session, source, calendar)
        if problems := expected.mismatches(plan):
            raise MaintenanceError("count check failed: " + "; ".join(problems))

        live = live_digest(conn, source)
        if live.rows != expected.total or live.distinct_keys != live.rows:
            raise MaintenanceError(f"snapshot source mismatch: {live}")
        conn.execute(
            text(
                "INSERT INTO dq.maintenance_runs (run_id, operation, operator, reason, source, "
                "rule_version, expected, observed, snapshot_rows, snapshot_sha256) VALUES (:run, "
                "'APPLY_ADJUSTED_STATUS', :op, :reason, :src, :rv, CAST(:exp AS jsonb), "
                "CAST(:obs AS jsonb), :n, :sha)"
            ),
            {"run": run_id, "op": operator, "reason": reason, "src": source,
             "rv": ACTIVE_BAR_RULES.version, "exp": _json(asdict(expected)),
             "obs": _json({"planned": dict(plan.planned), "transitions": dict(plan.transitions)}),
             "n": live.rows, "sha": live.sha256},
        )  # fmt: skip
        conn.execute(
            text(
                f"INSERT INTO dq.status_snapshot_rows (run_id, {KEY_COLS}, quality_status, "
                f"quality_score, updated_at) SELECT :run, {KEY_COLS}, quality_status, "
                "quality_score, updated_at FROM md.bars WHERE source = :src AND adjustment = :adj"
            ),
            {"run": run_id, "src": source, "adj": ADJ},
        )
        snap = snapshot_digest(conn, run_id)
        if snap != live:
            raise MaintenanceError(f"snapshot verification failed: snapshot {snap} != live {live}")

        updated = _write_decisions(session, source, decisions)
        if updated != expected.total:
            raise MaintenanceError(f"updated {updated} rows, expected {expected.total}")

        session.flush()
        replan, _ = _compute(session, source, calendar)
        if replan.pending_changes or replan.planned != plan.planned:
            raise MaintenanceError(
                f"post-apply dry run not clean: {replan.pending_changes} pending, "
                f"{dict(replan.transitions)}"
            )
        after = invariants(conn, source)
        if after != before:
            changed = [k for k in before if before[k] != after[k]]
            raise MaintenanceError(f"protected data changed: {changed}")
        if _before_commit is not None:
            _before_commit(conn)
    return MaintenanceResult(
        run_id=run_id, operation="APPLY_ADJUSTED_STATUS", rows=plan.rows,
        snapshot_sha256=live.sha256, planned=dict(plan.planned),
        transitions=dict(plan.transitions), updated_rows=updated,
    )  # fmt: skip


# ---- rollback -------------------------------------------------------------------------------


def rollback_adjusted_statuses(
    engine: Engine,
    run_id: uuid.UUID,
    *,
    operator: str,
    reason: str,
) -> MaintenanceResult:
    """Restore quality_status, quality_score and updated_at of the SPLIT_DIVIDEND rows from
    the snapshot of an APPLY run. Aborts on any checksum / count / uniqueness / key mismatch,
    or if rows were added or removed since the snapshot."""
    if not operator.strip() or not reason.strip():
        raise MaintenanceError("operator and reason are required")
    rollback_id = uuid.uuid4()
    with engine.connect() as conn, conn.begin():
        acquire_xact_lock(conn, MD_BARS_WRITE_LOCK, wait=False)
        _require_owner(conn)
        _require_tables(conn)
        header = conn.execute(
            text(
                "SELECT source, snapshot_rows, snapshot_sha256 FROM dq.maintenance_runs "
                "WHERE run_id = :run AND operation = 'APPLY_ADJUSTED_STATUS'"
            ),
            {"run": run_id},
        ).one_or_none()
        if header is None:
            raise MaintenanceError(f"no APPLY_ADJUSTED_STATUS run {run_id}")
        source, n, sha = header
        if conn.execute(
            text("SELECT 1 FROM dq.maintenance_runs WHERE reverts_run_id = :run"), {"run": run_id}
        ).first():
            raise MaintenanceError(f"run {run_id} was already rolled back")

        snap = snapshot_digest(conn, run_id)
        if snap.rows != n or snap.sha256 != sha:
            raise MaintenanceError(f"snapshot corrupted: header ({n}, {sha}) != stored {snap}")
        if snap.distinct_keys != snap.rows:
            raise MaintenanceError(
                f"snapshot has duplicate keys ({snap.rows} rows, {snap.distinct_keys} keys)"
            )
        live_rows = conn.execute(
            text("SELECT count(*) FROM md.bars WHERE source = :src AND adjustment = :adj"),
            {"src": source, "adj": ADJ},
        ).scalar_one()
        matched = conn.execute(
            text(
                f"SELECT count(*) FROM dq.status_snapshot_rows s JOIN md.bars b USING ({KEY_COLS}) "
                "WHERE s.run_id = :run"
            ),
            {"run": run_id},
        ).scalar_one()
        if matched != n or live_rows != n:
            raise MaintenanceError(
                f"live rows do not match snapshot: snapshot {n}, matched {matched}, "
                f"live {live_rows} (extra or missing rows)"
            )
        before = invariants(conn, source)

        # Restore the original updated_at: the md.bars updated_at trigger would overwrite it,
        # so it is disabled for this transaction only (ALTER TABLE is transactional and holds
        # an ACCESS EXCLUSIVE lock on md.bars until commit/rollback).
        assert_xact_lock_held(conn)
        conn.execute(text("ALTER TABLE md.bars DISABLE TRIGGER trg_20_set_updated_at"))
        result = conn.execute(
            text(
                "UPDATE md.bars b SET quality_status = s.quality_status, "
                "quality_score = s.quality_score, updated_at = s.updated_at "
                "FROM dq.status_snapshot_rows s WHERE s.run_id = :run "
                "AND b.instrument_id = s.instrument_id AND b.source = s.source "
                "AND b.interval = s.interval AND b.adjustment = s.adjustment "
                "AND b.bar_start_ts = s.bar_start_ts AND b.adjustment = :adj"
            ),
            {"run": run_id, "adj": ADJ},
        )
        conn.execute(text("ALTER TABLE md.bars ENABLE TRIGGER trg_20_set_updated_at"))
        if result.rowcount != n:
            raise MaintenanceError(f"restored {result.rowcount} rows, expected {n}")
        restored = live_digest(conn, source)
        if restored.sha256 != sha or restored.rows != n:
            raise MaintenanceError("post-rollback state does not equal the snapshot")
        after = invariants(conn, source)
        if after != before:
            raise MaintenanceError(
                f"protected data changed: {[k for k in before if before[k] != after[k]]}"
            )
        conn.execute(
            text(
                "INSERT INTO dq.maintenance_runs (run_id, operation, reverts_run_id, operator, "
                "reason, source, snapshot_rows, snapshot_sha256) VALUES (:id, "
                "'ROLLBACK_ADJUSTED_STATUS', :run, :op, :reason, :src, :n, :sha)"
            ),
            {"id": rollback_id, "run": run_id, "op": operator, "reason": reason, "src": source,
             "n": n, "sha": sha},
        )  # fmt: skip
    return MaintenanceResult(
        run_id=rollback_id, operation="ROLLBACK_ADJUSTED_STATUS", rows=n, snapshot_sha256=sha,
        planned={}, transitions={}, updated_rows=n,
    )  # fmt: skip


def _json(value: Any) -> str:
    import json

    return json.dumps(value, default=str, sort_keys=True)


@dataclass
class ReplayCell:
    bars: int = 0
    flagged: int = 0  # bars with a price-move finding (kind=return)
    suspect_or_worse: int = 0

    @property
    def ppm(self) -> float:
        return round(1e6 * self.flagged / self.bars, 1) if self.bars else 0.0


def replay_price_rules(
    session: Session,
    versions: tuple[str, ...] = ("bars-v1", "bars-v2"),
    *,
    source: str = "yfinance",
    intervals: tuple[Interval, ...] | None = None,
    calendar: ExchangeCalendar | None = None,
) -> dict[tuple[str, str, str], ReplayCell]:
    """Re-run bar checks under each rule set over stored history, read-only.
    Key: (rule version, interval, asset type). Nothing is written."""
    from pqp.core.asset_profiles import profile_for
    from pqp.market_data.quality.bar_checks import check_bars
    from pqp.market_data.quality.base import DEFAULT_THRESHOLDS, CheckContext
    from pqp.market_data.quality.rules import get_ruleset
    from pqp.storage.models import ref

    calendar = calendar or get_calendar()
    out: dict[tuple[str, str, str], ReplayCell] = {}
    series = session.execute(
        select(md.Bar.instrument_id, md.Bar.interval, md.Bar.adjustment, ref.Instrument.asset_type)
        .join(ref.Instrument, ref.Instrument.instrument_id == md.Bar.instrument_id)
        .where(
            md.Bar.source == source,
            md.Bar.adjustment.in_([PriceAdjustment.SPLIT, PriceAdjustment.NONE]),
        )
        .distinct()
    ).all()
    for iid, interval, adjustment, asset_type in sorted(series):
        iv = Interval(interval)
        if intervals is not None and iv not in intervals:
            continue
        bars = store.load_bars(session, iid, source, iv, PriceAdjustment(adjustment))
        ctx = CheckContext(
            instrument_id=iid,
            profile=profile_for(asset_type),
            thresholds=DEFAULT_THRESHOLDS[asset_type],
            interval=iv,
        )
        for version in versions:
            result = check_bars(bars, ctx, calendar, source=source, rules=get_ruleset(version))
            flagged = {i.affected_from for i in result.issues if i.details.get("kind") == "return"}
            statuses = result.statuses(bars)
            cell = out.setdefault((version, iv.value, asset_type.value), ReplayCell())
            cell.bars += len(bars)
            cell.flagged += len(flagged)
            cell.suspect_or_worse += sum(
                1 for s, _ in statuses.values() if s is not QualityStatus.VALID
            )
    return out
