"""R10-1: persistent LOCAL market-data store (2026-12-19).

An independent SQLite file under $PQP_HOME/data (stdlib `sqlite3`; never the production
PostgreSQL `pqp`, never `pqp_test`). It lets the research terminal keep 1d / 1h / 15m history
across restarts. Opt-in only: the hub uses it when PQP_MARKET_STORE=sqlite (default: off).

Rules (mirroring the md layer of CLAUDE.md 4.4 at local scale):
- one row per (symbol, interval, adjustment, source, bar_start_ts); different sources and
  different adjustment bases are NEVER merged or overwritten by each other;
- a changed vendor value is kept: the old row goes to `bar_revisions` (append-only) first;
- every row records provider, bar_start_ts (UTC), received_at, ingested_at, trust;
- `ingest_runs` records each window fetch (resume after an interrupted backfill);
- schema version in `meta` (forward-only; an unknown newer version is refused).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bars (
  symbol TEXT NOT NULL, interval TEXT NOT NULL, adjustment TEXT NOT NULL, source TEXT NOT NULL,
  bar_start_ts TEXT NOT NULL, open REAL, high REAL, low REAL, close REAL, volume REAL,
  received_at TEXT NOT NULL, ingested_at TEXT NOT NULL, trust TEXT NOT NULL,
  revision INTEGER NOT NULL,
  PRIMARY KEY (symbol, interval, adjustment, source, bar_start_ts));
CREATE TABLE IF NOT EXISTS bar_revisions (
  symbol TEXT NOT NULL, interval TEXT NOT NULL, adjustment TEXT NOT NULL, source TEXT NOT NULL,
  bar_start_ts TEXT NOT NULL, revision INTEGER NOT NULL, open REAL, high REAL, low REAL,
  close REAL, volume REAL, received_at TEXT NOT NULL, archived_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ingest_runs (
  run_id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, symbol TEXT NOT NULL,
  interval TEXT NOT NULL, window_start TEXT NOT NULL, window_end TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL, rows_new INTEGER,
  rows_changed INTEGER, rows_same INTEGER, error TEXT);
CREATE TRIGGER IF NOT EXISTS bar_revisions_append_only_u BEFORE UPDATE ON bar_revisions
  BEGIN SELECT RAISE(ABORT, 'bar_revisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS bar_revisions_append_only_d BEFORE DELETE ON bar_revisions
  BEGIN SELECT RAISE(ABORT, 'bar_revisions is append-only'); END;
"""


@dataclass(frozen=True, slots=True)
class StoredRow:
    symbol: str
    interval: str
    adjustment: str
    source: str
    bar_start_ts: datetime
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    volume: float | None
    received_at: datetime
    trust: str = "UNVERIFIED"


@dataclass(frozen=True, slots=True)
class WriteResult:
    new: int
    changed: int
    same: int
    duplicates_in_batch: int


def _iso(t: datetime) -> str:
    if t.tzinfo is None:
        raise ValueError("naive datetime refused (UTC required)")
    return t.astimezone(UTC).isoformat()


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s)


class LocalBarStore:
    def __init__(self, path: Path, *, clock: Callable[[], datetime] | None = None) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        row = self._db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row is None:
            self._db.execute(
                "INSERT INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
            )
        elif int(row[0]) > SCHEMA_VERSION:
            raise RuntimeError(f"local store schema {row[0]} is newer than this code "
                               f"({SCHEMA_VERSION}); refusing to open")  # fmt: skip

    def close(self) -> None:
        self._db.close()

    @property
    def schema_version(self) -> int:
        return int(
            self._db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        )

    # ---- writes ----------------------------------------------------------------------------------

    def upsert(self, rows: Iterable[StoredRow]) -> WriteResult:
        """Idempotent upsert; a changed value archives the previous row first (one transaction)."""
        now = _iso(self._clock())
        batch: dict[tuple[str, str, str, str, str], StoredRow] = {}
        dup = 0
        for r in rows:
            k = (r.symbol, r.interval, r.adjustment, r.source, _iso(r.bar_start_ts))
            dup += k in batch
            batch[k] = r  # the last delivered row of a repeated bar wins
        new = changed = same = 0
        cur = self._db.cursor()
        cur.execute("BEGIN IMMEDIATE")
        try:
            for k, r in batch.items():
                old = cur.execute(
                    "SELECT open, high, low, close, volume, received_at, revision FROM bars "
                    "WHERE symbol=? AND interval=? AND adjustment=? AND source=? "
                    "AND bar_start_ts=?",
                    k).fetchone()  # fmt: skip
                vals = (r.open, r.high, r.low, r.close, r.volume)
                if old is None:
                    cur.execute("INSERT INTO bars VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (*k, *vals, _iso(r.received_at), now, r.trust, 1))  # fmt: skip
                    new += 1
                elif tuple(old[:5]) == vals:
                    same += 1
                else:
                    cur.execute("INSERT INTO bar_revisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (*k, old[6], *old[:5], old[5], now))  # fmt: skip
                    cur.execute(
                        "UPDATE bars SET open=?, high=?, low=?, close=?, volume=?, received_at=?,"
                        " ingested_at=?, trust=?, revision=revision+1 WHERE symbol=? AND "
                        "interval=? AND adjustment=? AND source=? AND bar_start_ts=?",
                        (*vals, _iso(r.received_at), now, r.trust, *k))  # fmt: skip
                    changed += 1
            cur.execute("COMMIT")
        except BaseException:
            cur.execute("ROLLBACK")
            raise
        return WriteResult(new, changed, same, dup)

    def start_run(self, source: str, symbol: str, interval: str, start: datetime,
                  end: datetime) -> int:  # fmt: skip
        cur = self._db.execute(
            "INSERT INTO ingest_runs (source, symbol, interval, window_start, window_end, "
            "started_at, status) VALUES (?,?,?,?,?,?, 'RUNNING')",
            (source, symbol, interval, _iso(start), _iso(end), _iso(self._clock())))  # fmt: skip
        return int(cur.lastrowid or 0)

    def finish_run(self, run_id: int, result: WriteResult | None, error: str | None = None) -> None:
        self._db.execute(
            "UPDATE ingest_runs SET finished_at=?, status=?, rows_new=?, rows_changed=?, "
            "rows_same=?, error=? WHERE run_id=?",
            (_iso(self._clock()), "FAILED" if error else "SUCCEEDED",
             result.new if result else None, result.changed if result else None,
             result.same if result else None, (error or "")[:300] or None, run_id))  # fmt: skip

    def interrupted_runs(self) -> list[tuple[int, str, str, str, datetime, datetime]]:
        """Runs left RUNNING by a previous process (resume their windows)."""
        return [(r[0], r[1], r[2], r[3], _dt(r[4]), _dt(r[5])) for r in self._db.execute(
            "SELECT run_id, source, symbol, interval, window_start, window_end FROM ingest_runs "
            "WHERE status='RUNNING' ORDER BY run_id")]  # fmt: skip

    def mark_abandoned(self, run_ids: Sequence[int]) -> None:
        for rid in run_ids:
            self._db.execute("UPDATE ingest_runs SET status='ABANDONED', finished_at=? "
                             "WHERE run_id=? AND status='RUNNING'",
                             (_iso(self._clock()), rid))  # fmt: skip

    # ---- reads -----------------------------------------------------------------------------------

    def last_bar_start(self, symbol: str, interval: str, source: str,
                       adjustment: str) -> datetime | None:  # fmt: skip
        row = self._db.execute(
            "SELECT max(bar_start_ts) FROM bars WHERE symbol=? AND interval=? AND source=? AND "
            "adjustment=?", (symbol, interval, source, adjustment)).fetchone()  # fmt: skip
        return _dt(row[0]) if row and row[0] else None

    def rows(self, symbol: str, interval: str, source: str, adjustment: str,
             since: datetime | None = None) -> list[StoredRow]:  # fmt: skip
        q = ("SELECT symbol, interval, adjustment, source, bar_start_ts, open, high, low, close, "
             "volume, received_at, trust FROM bars WHERE symbol=? AND interval=? AND source=? "
             "AND adjustment=?")  # fmt: skip
        args: list[object] = [symbol, interval, source, adjustment]
        if since is not None:
            q += " AND bar_start_ts >= ?"
            args.append(_iso(since))
        return [StoredRow(r[0], r[1], r[2], r[3], _dt(r[4]), r[5], r[6], r[7], r[8], r[9],
                          _dt(r[10]), r[11])
                for r in self._db.execute(q + " ORDER BY bar_start_ts", args)]  # fmt: skip

    def series_keys(self) -> list[tuple[str, str, str, str]]:
        return [
            tuple(r)
            for r in self._db.execute(
                "SELECT DISTINCT symbol, interval, source, adjustment FROM bars ORDER BY 1, 2"
            )
        ]

    def counts(self) -> dict[str, int]:
        q = self._db.execute
        return {"bars": q("SELECT count(*) FROM bars").fetchone()[0],
                "revisions": q("SELECT count(*) FROM bar_revisions").fetchone()[0],
                "runs": q("SELECT count(*) FROM ingest_runs").fetchone()[0],
                "runs_failed": q("SELECT count(*) FROM ingest_runs WHERE status='FAILED'"
                                 ).fetchone()[0]}  # fmt: skip


def missing_starts(stored: Sequence[datetime], expected: Sequence[datetime]) -> list[datetime]:
    """Expected bar starts (from the trading calendar) that are not stored: the gaps."""
    have = set(stored)
    return [t for t in expected if t not in have]
