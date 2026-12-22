# ruff: noqa: E501 - long SQL literals
"""Migration 0004 PROPOSAL SQL, evidence/permission rules and data admission, on the *_test DB.

The proposal SQL runs only inside test transactions that are always rolled back. Permission
tests use TEST_SUPERUSER_URL to create the pqp_reviewer role *inside* such a transaction, so
no role or object is ever committed to the cluster. Rows are fictitious (ZZ* symbols).
"""

import itertools
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import Connection, inspect, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from pqp.core.enums import Interval, PriceAdjustment, QualityStatus
from pqp.market_data.access import (
    Admission,
    DataRequest,
    NoReviews,
    Purpose,
    Review,
    ReviewDecision,
    SqlReviewStore,
    classify,
    load_bars,
    validate_evidence,
)
from pqp.market_data.quality.rules import BARS_V1, BARS_V2, rules_to_json

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
UPGRADE = (ROOT / "docs/migrations/0004/upgrade.sql").read_text()
DOWNGRADE = (ROOT / "docs/migrations/0004/downgrade.sql").read_text()
T0 = datetime(2026, 10, 1, 13, 30, tzinfo=UTC)
FILING = {"type": "REGULATORY_FILING", "reference": "0001682852-26-000123"}


def run_script(conn: Connection, sql: str) -> None:
    """Multi-statement script on the same (rolled-back) transaction, no % parsing."""
    with conn.connection.dbapi_connection.cursor() as cur:  # type: ignore[union-attr]
        cur.execute(sql)


def db_error(conn: Connection, sql: str, params: dict[str, Any] | None = None) -> str:
    sp = conn.begin_nested()
    try:
        conn.execute(text(sql), params or {})
    except DBAPIError as exc:
        sp.rollback()
        return f"{getattr(exc.orig, 'sqlstate', '')} {exc.orig}"
    sp.rollback()
    raise AssertionError("statement unexpectedly succeeded")


def make_reviewer(conn: Connection, login: str, member: bool) -> None:
    """Roles are created inside the caller's transaction, which is always rolled back."""
    if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = 'pqp_reviewer'")).first():
        conn.execute(text("CREATE ROLE pqp_reviewer NOLOGIN"))
    conn.execute(text(f"CREATE ROLE {login} NOLOGIN"))
    if member:
        conn.execute(text(f"GRANT pqp_reviewer TO {login}"))
    for stmt in (
        f"GRANT USAGE ON SCHEMA dq, ref, md TO {login}",
        f"GRANT SELECT, INSERT ON dq.reviews TO {login}",
        f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA dq TO {login}",
        f"GRANT SELECT ON ref.data_sources TO {login}",
    ):
        conn.execute(text(stmt))


def as_user(conn: Connection, login: str | None) -> None:
    conn.execute(
        text(f"SET SESSION AUTHORIZATION {login}" if login else "RESET SESSION AUTHORIZATION")
    )


def seed_instrument(conn: Connection, symbol: str = "ZZADM") -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO ref.instruments (canonical_symbol, market, asset_type, currency, value_unit, is_tradable, "
                "has_financial_statements) VALUES (:s, 'US', 'STOCK', 'USD', 'PRICE', true, true) RETURNING instrument_id"
            ),
            {"s": symbol},
        ).scalar_one()
    )


def seed_raw(conn: Connection) -> int:
    return int(
        conn.execute(
            text(
                "INSERT INTO raw.payloads (source, endpoint, received_at, payload_text, payload_sha256) "
                "VALUES ('yfinance', 'test', now(), 'test', repeat('0', 64)) RETURNING raw_id"
            )
        ).scalar_one()
    )


def seed_bar(
    conn: Connection, iid: int, ts: datetime, status: str, final: bool, raw: int | None
) -> None:
    conn.execute(text("SELECT pg_advisory_xact_lock(7301000001)"))  # 0004 md.bars write guard
    conn.execute(
        text(
            "INSERT INTO md.bars (instrument_id, source, interval, adjustment, bar_start_ts, close, source_ts, "
            "received_at, quality_status, is_final, raw_ref_id) VALUES (:i, 'yfinance', '1d', 'SPLIT', :ts, 100, "
            ":ts, :ts, :st, :f, :raw)"
        ),
        {"i": iid, "ts": ts, "st": status, "f": final, "raw": raw},
    )


REVIEW_SQL = (
    "INSERT INTO dq.reviews (reviewer, instrument_id, source, interval, adjustment, bar_from, bar_to, "
    "decision, evidence, reviewed_at) VALUES (coalesce(CAST(:who AS varchar), session_user), :i, 'yfinance', "
    "'1d', 'SPLIT', :a, :b, :d, CAST(:e AS jsonb), coalesce(CAST(:at AS timestamptz), now()))"
)


def review_params(
    iid: int,
    a: datetime,
    decision: str,
    evidence: dict[str, Any],
    b: datetime | None = None,
    who: str | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    return {
        "i": iid,
        "a": a,
        "b": b or a,
        "d": decision,
        "e": json.dumps(evidence),
        "who": who,
        "at": at,
    }


# ---- objects, seed, immutability, downgrade guard (as the app role pqp) --------------------


def test_upgrade_objects_seed_and_downgrade(conn: Connection) -> None:
    run_script(conn, UPGRADE)
    insp = inspect(conn)
    assert {
        "reviews",
        "rule_sets",
        "admission_manifests",
        "maintenance_runs",
        "status_snapshot_rows",
    } <= set(insp.get_table_names(schema="dq"))
    assert "v_bar_admission" in insp.get_view_names(schema="curated")
    rows = {
        r.version: r
        for r in conn.execute(
            text(
                "SELECT version, definition, activated_at, retired_at, now() AS tx_now FROM dq.rule_sets"
            )
        )
    }
    assert rows["bars-v1"].definition == json.loads(json.dumps(rules_to_json(BARS_V1)))
    assert rows["bars-v2"].definition == json.loads(json.dumps(rules_to_json(BARS_V2)))
    # no hard-coded timestamps: v1 has no recorded activation, other stamps are migration time
    assert (
        rows["bars-v1"].activated_at is None
        and rows["bars-v1"].retired_at == rows["bars-v1"].tx_now
    )
    assert (
        rows["bars-v2"].activated_at == rows["bars-v2"].tx_now
        and rows["bars-v2"].retired_at is None
    )
    assert "immutable" in db_error(
        conn, "UPDATE dq.rule_sets SET definition = '{}' WHERE version = 'bars-v2'"
    )
    assert "immutable" in db_error(conn, "DELETE FROM dq.rule_sets WHERE version = 'bars-v1'")
    # refused either by the FK from dq.maintenance_runs or by the append-only trigger
    assert re.search("append-only|cannot truncate", db_error(conn, "TRUNCATE dq.rule_sets"))
    run_script(conn, DOWNGRADE)  # freshly seeded, nothing used -> allowed
    assert not {"reviews", "rule_sets", "maintenance_runs"} & set(
        inspect(conn).get_table_names(schema="dq")
    )
    assert "bars" in inspect(conn).get_table_names(schema="md")


@pytest.mark.parametrize(("setup_sql", "message"), [
    ("INSERT INTO dq.reviews (reviewer, instrument_id, source, interval, adjustment, bar_from, bar_to, decision) "
     "SELECT 't', instrument_id, 'yfinance', '1d', 'SPLIT', now(), now(), 'NEEDS_SECOND_SOURCE' FROM ref.instruments LIMIT 1",
     "dq.reviews contains data"),
    ("INSERT INTO dq.admission_manifests VALUES (gen_random_uuid(), now(), 'BACKTEST', NULL, '{}', 0, 0, '[]')",
     "dq.admission_manifests contains data"),
    ("INSERT INTO dq.maintenance_runs (run_id, operation, operator, reason, source, snapshot_rows, snapshot_sha256) "
     "VALUES (gen_random_uuid(), 'APPLY_ADJUSTED_STATUS', 't', 't', 'yfinance', 0, repeat('0', 64))",
     "dq.maintenance_runs contains data"),
    ("INSERT INTO dq.rule_sets (version, kind, description, definition) VALUES ('bars-v3', 'bars', 'x', '{}')",
     "history or lifecycle changed"),
    ("UPDATE dq.rule_sets SET retired_at = now() WHERE version = 'bars-v2'",
     "history or lifecycle changed"),
])  # fmt: skip
def test_downgrade_refuses_when_data_exists(conn: Connection, setup_sql: str, message: str) -> None:
    run_script(conn, UPGRADE)
    seed_instrument(conn)
    conn.execute(text(setup_sql))
    sp = conn.begin_nested()
    with pytest.raises(psycopg.Error, match=message):  # raw DBAPI cursor -> psycopg error
        run_script(conn, DOWNGRADE)
    sp.rollback()
    assert "reviews" in inspect(conn).get_table_names(schema="dq")  # nothing was dropped


# ---- evidence + permission ----------------------------------------------------------------


@pytest.mark.parametrize(("decision", "evidence", "error"), [
    ("CONFIRMED_ERROR", {}, "unknown or missing type"),
    ("CONFIRMED_ERROR", {"type": "GUESS", "reference": "abc"}, "unknown or missing type"),
    ("CONFIRMED_ERROR", {"type": "VENDOR_CORRECTION", "reference": "x"}, "3-500 characters"),
    ("CONFIRMED_ERROR", {"type": "MANUAL_NOTE", "reference": "looks wrong"}, "MANUAL_NOTE cannot support"),
    ("CONFIRMED_ERROR", {"type": "REGULATORY_FILING", "reference": "8-K august"}, "SEC accession"),
    ("CONFIRMED_ERROR", {"type": "PRESS_RELEASE", "reference": "http://plain"}, "https URL"),
    ("CONFIRMED_ERROR", {"type": "SECOND_SOURCE", "reference": "x-check", "source": "nope", "observed": {"c": 1}}, "unknown second source"),
    ("CONFIRMED_ERROR", {"type": "SECOND_SOURCE", "reference": "x-check", "source": "yfinance", "observed": {"c": 1}}, "must differ"),
    ("CONFIRMED_ERROR", {"type": "SECOND_SOURCE", "reference": "x-check", "source": "fmp"}, "observed"),
    ("CONFIRMED_REAL", {}, "unknown or missing type"),
    ("CONFIRMED_REAL", FILING, "requires membership in role pqp_reviewer"),
])  # fmt: skip
def test_evidence_and_permission_rejections(
    conn: Connection, decision: str, evidence: dict[str, Any], error: str
) -> None:
    run_script(conn, UPGRADE)
    iid = seed_instrument(conn)
    assert error in db_error(conn, REVIEW_SQL, review_params(iid, T0, decision, evidence))


def test_accepted_reviews_for_app_role(conn: Connection) -> None:
    run_script(conn, UPGRADE)
    iid = seed_instrument(conn)
    for decision, evidence in [
        ("NEEDS_SECOND_SOURCE", {}),
        ("NEEDS_SECOND_SOURCE", {"type": "MANUAL_NOTE", "reference": "check FMP"}),
        ("CONFIRMED_ERROR", {"type": "VENDOR_CORRECTION", "reference": "yahoo ticket 4711"}),
        (
            "CONFIRMED_ERROR",
            {
                "type": "SECOND_SOURCE",
                "reference": "fmp close",
                "source": "fmp",
                "observed": {"close": "1"},
            },
        ),
    ]:
        conn.execute(text(REVIEW_SQL), review_params(iid, T0, decision, evidence))
    assert "append-only" in db_error(conn, "DELETE FROM dq.reviews")


def test_python_and_db_agree_on_evidence(conn: Connection) -> None:
    run_script(conn, UPGRADE)
    iid = seed_instrument(conn)
    known = frozenset(conn.execute(text("SELECT code FROM ref.data_sources")).scalars())
    cases: list[dict[str, Any]] = [
        {},
        FILING,
        {"type": "REGULATORY_FILING", "reference": "nope"},
        {"type": "PRESS_RELEASE", "reference": "https://ir.example/x"},
        {"type": "MANUAL_NOTE", "reference": "abc"},
        {"type": "SECOND_SOURCE", "reference": "fmp", "source": "fmp", "observed": {"close": 1}},
        {"type": "SECOND_SOURCE", "reference": "fmp", "source": "ghost", "observed": {"close": 1}},
        {"type": "VENDOR_CORRECTION", "reference": "  "},
        {"type": "X", "reference": "abc"},
    ]
    for decision, evidence in itertools.product(["CONFIRMED_ERROR", "NEEDS_SECOND_SOURCE"], cases):
        python_ok = not validate_evidence(ReviewDecision(decision), evidence, "yfinance", known)
        sp = conn.begin_nested()
        try:
            conn.execute(text(REVIEW_SQL), review_params(iid, T0, decision, evidence))
            db_ok = True
        except DBAPIError:
            db_ok = False
        sp.rollback()
        assert python_ok == db_ok, (decision, evidence)


def test_confirmed_real_requires_reviewer_role(su: Connection) -> None:
    run_script(su, UPGRADE)
    iid = seed_instrument(su)
    make_reviewer(su, "zz_reviewer_member", member=True)
    make_reviewer(su, "zz_reviewer_outsider", member=False)
    params = review_params(iid, T0, "CONFIRMED_REAL", FILING)

    as_user(su, "zz_reviewer_outsider")
    assert "requires membership in role pqp_reviewer" in db_error(su, REVIEW_SQL, params)
    as_user(su, "zz_reviewer_member")
    su.execute(text(REVIEW_SQL), params)  # member; reviewer defaults to the login -> accepted
    assert "reviewer must be the login" in db_error(
        su, REVIEW_SQL, {**params, "who": "someone_else"}
    )
    assert "SEC accession" in db_error(
        su,
        REVIEW_SQL,
        review_params(
            iid, T0, "CONFIRMED_REAL", {"type": "REGULATORY_FILING", "reference": "nope"}
        ),
    )
    as_user(su, None)
    assert su.execute(text("SELECT reviewer, decision FROM dq.reviews")).all() == [
        ("zz_reviewer_member", "CONFIRMED_REAL")
    ]


# ---- view vs Python policy -------------------------------------------------------------------


def test_view_matches_python_exhaustively(su: Connection) -> None:
    run_script(su, UPGRADE)
    iid = seed_instrument(su)
    raw = seed_raw(su)
    make_reviewer(su, "zz_reviewer_member", member=True)
    combos = list(
        itertools.product(
            ["VALID", "SUSPECT", "INVALID", "UNCHECKED"],
            [True, False],
            [True, False],
            [None, "CONFIRMED_REAL", "CONFIRMED_ERROR", "NEEDS_SECOND_SOURCE"],
        )
    )
    expected: dict[datetime, Admission] = {}
    for n, (status, final, lineage, decision) in enumerate(combos):
        ts = T0 + timedelta(days=n)
        seed_bar(su, iid, ts, status, final, raw if lineage else None)
        review = None
        if decision:
            evidence: dict[str, Any] = (
                {}
                if decision == "NEEDS_SECOND_SOURCE"
                else FILING
                if decision == "CONFIRMED_REAL"
                else {"type": "VENDOR_CORRECTION", "reference": "ticket 1"}
            )
            as_user(su, "zz_reviewer_member")
            su.execute(text(REVIEW_SQL), review_params(iid, ts, decision, evidence))
            as_user(su, None)
            review = Review(
                ReviewDecision(decision), "zz_reviewer_member", T0, evidence, source="yfinance"
            )
        expected[ts] = classify(
            QualityStatus(status), is_final=final, has_lineage=lineage, review=review
        )[0]
    view = dict(
        su.execute(
            text(
                "SELECT bar_start_ts, admission FROM curated.v_bar_admission WHERE instrument_id = :i"
            ),
            {"i": iid},
        ).all()
    )
    assert len(expected) == 64
    assert {ts: Admission(a) for ts, a in view.items()} == expected


def test_review_boundaries_and_latest_wins(su: Connection) -> None:
    run_script(su, UPGRADE)
    iid = seed_instrument(su)
    raw = seed_raw(su)
    make_reviewer(su, "zz_reviewer_member", member=True)
    days = [T0 + timedelta(days=d) for d in range(5)]
    for ts in days:
        seed_bar(su, iid, ts, "SUSPECT", True, raw)
    as_user(su, "zz_reviewer_member")
    # inclusive range [day1, day3]
    su.execute(
        text(REVIEW_SQL),
        review_params(
            iid, days[1], "CONFIRMED_REAL", FILING, b=days[3], at=T0 + timedelta(days=30)
        ),
    )
    # a later review on day3 overrides; an earlier one on day1 does not
    su.execute(
        text(REVIEW_SQL),
        review_params(iid, days[3], "NEEDS_SECOND_SOURCE", {}, at=T0 + timedelta(days=31)),
    )
    su.execute(
        text(REVIEW_SQL),
        review_params(
            iid,
            days[1],
            "CONFIRMED_ERROR",
            {"type": "VENDOR_CORRECTION", "reference": "old ticket"},
            at=T0 + timedelta(days=29),
        ),
    )
    as_user(su, None)
    view = dict(
        su.execute(
            text(
                "SELECT bar_start_ts, admission FROM curated.v_bar_admission WHERE instrument_id = :i"
            ),
            {"i": iid},
        ).all()
    )
    assert [view[d] for d in days] == [
        "QUARANTINED",
        "ADMITTED_REVIEWED",
        "ADMITTED_REVIEWED",
        "QUARANTINED",
        "QUARANTINED",
    ]
    with Session(bind=su) as session:
        reviews = SqlReviewStore(session).reviews(
            iid, "yfinance", Interval.D1, PriceAdjustment.SPLIT, None, None
        )
        python = {
            d: classify(
                QualityStatus.SUSPECT, is_final=True, has_lineage=True, review=reviews.get(d)
            )[0].value
            for d in days
        }
    assert python == {d: view[d] for d in days}


# ---- loading by purpose (current 0003 schema, no reviews) ------------------------------------


def seed_matrix(conn: Connection) -> int:
    iid = seed_instrument(conn)
    raw = seed_raw(conn)
    for d, status, final, lineage in [
        (0, "VALID", True, True),
        (1, "SUSPECT", True, True),
        (2, "INVALID", True, True),
        (3, "UNCHECKED", True, True),
        (4, "VALID", False, True),
        (5, "VALID", True, False),
    ]:
        seed_bar(conn, iid, T0 + timedelta(days=d), status, final, raw if lineage else None)
    return iid


@pytest.mark.parametrize(("purpose", "expected"), [
    (Purpose.SIGNAL, [0]), (Purpose.BACKTEST, [0]), (Purpose.RESEARCH, [0]),
    (Purpose.INTRADAY_RESEARCH, [0, 4]), (Purpose.DISPLAY, [0, 1, 2, 3, 4, 5]),
])  # fmt: skip
def test_load_bars_by_purpose(
    conn: Connection, session: Session, purpose: Purpose, expected: list[int]
) -> None:
    iid = seed_matrix(conn)
    request = DataRequest(
        instrument_ids=(iid,),
        interval=Interval.D1,
        price_basis=PriceAdjustment.SPLIT,
        source="yfinance",
        purpose=purpose,
    )
    data = load_bars(session, request, NoReviews())
    assert [b.bar_start_ts for b in data.bars] == [T0 + timedelta(days=d) for d in expected]
    assert data.manifest.used_bars == len(expected) and data.manifest.excluded_bars == 6 - len(
        expected
    )


def test_research_opt_in_and_manifest(conn: Connection, session: Session, tmp_path: Path) -> None:
    iid = seed_matrix(conn)
    request = DataRequest(
        instrument_ids=(iid,),
        interval=Interval.D1,
        price_basis=PriceAdjustment.SPLIT,
        source="yfinance",
        purpose=Purpose.RESEARCH,
        include_quarantined=True,
    )
    data = load_bars(session, request, NoReviews())
    assert [b.quality_status for b in data.bars] == [
        QualityStatus.VALID,
        QualityStatus.SUSPECT,
        QualityStatus.UNCHECKED,
    ]
    groups = {(g.quality_status, g.admission, g.used): g for g in data.manifest.groups}
    rejected = groups[("INVALID", "REJECTED", False)]
    assert (
        rejected.bar_times == [(T0 + timedelta(days=2)).isoformat()]
        and rejected.reason == "quality status INVALID"
    )
    for g in data.manifest.groups:
        assert (
            g.symbol == "ZZADM" and g.price_basis == "SPLIT" and g.source == "yfinance" and g.reason
        )
    saved = json.loads(data.manifest.write(tmp_path).read_text())
    assert saved["request"]["purpose"] == "RESEARCH" and saved["used_bars"] == 3


def test_sql_review_store_releases_suspect(su: Connection) -> None:
    run_script(su, UPGRADE)
    iid = seed_matrix(su)
    make_reviewer(su, "zz_reviewer_member", member=True)
    as_user(su, "zz_reviewer_member")
    su.execute(
        text(REVIEW_SQL), review_params(iid, T0 + timedelta(days=1), "CONFIRMED_REAL", FILING)
    )
    as_user(su, None)
    request = DataRequest(
        instrument_ids=(iid,),
        interval=Interval.D1,
        price_basis=PriceAdjustment.SPLIT,
        source="yfinance",
        purpose=Purpose.BACKTEST,
    )
    with Session(bind=su) as session:
        without = load_bars(session, request, NoReviews())
        with_reviews = load_bars(session, request, SqlReviewStore(session))
    assert len(without.bars) == 1 and len(with_reviews.bars) == 2
    assert with_reviews.bars[1].admission is Admission.ADMITTED_REVIEWED
