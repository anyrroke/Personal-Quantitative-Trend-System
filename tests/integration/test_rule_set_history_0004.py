# ruff: noqa: E501 - long SQL literals
"""Rule-set lifecycle protection and the downgrade's rule-history guard (migration 0004
PROPOSAL), as the owner role `pqp`, inside transactions that are always rolled back."""

import psycopg
import pytest
from sqlalchemy import Connection, inspect, text

from tests.integration.test_migration_0004_and_admission import (
    DOWNGRADE,
    UPGRADE,
    db_error,
    run_script,
    seed_instrument,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def up(conn: Connection) -> Connection:
    run_script(conn, UPGRADE)
    return conn


def lifecycle(conn: Connection) -> dict[str, tuple[bool, bool]]:
    """version -> (activated, retired)"""
    return {
        r.version: (r.activated_at is not None, r.retired_at is not None)
        for r in conn.execute(text("SELECT version, activated_at, retired_at FROM dq.rule_sets"))
    }


# ---- lifecycle trigger ----------------------------------------------------------------------


@pytest.mark.parametrize(("sql", "message"), [
    ("UPDATE dq.rule_sets SET activated_at = now() WHERE version = 'bars-v1'", "cannot be changed or reactivated"),
    ("UPDATE dq.rule_sets SET retired_at = NULL WHERE version = 'bars-v1'", "cannot be changed or reactivated"),
    ("UPDATE dq.rule_sets SET retired_at = retired_at + interval '1 day' WHERE version = 'bars-v1'", "cannot be changed or reactivated"),
    ("UPDATE dq.rule_sets SET activated_at = NULL WHERE version = 'bars-v2'", "already recorded"),
    ("UPDATE dq.rule_sets SET activated_at = activated_at - interval '1 day' WHERE version = 'bars-v2'", "already recorded"),
    ("UPDATE dq.rule_sets SET definition = '{}' WHERE version = 'bars-v1'", "immutable"),
    ("UPDATE dq.rule_sets SET created_at = now() - interval '1 day' WHERE version = 'bars-v2'", "immutable"),
    ("DELETE FROM dq.rule_sets WHERE version = 'bars-v1'", "immutable"),
])  # fmt: skip
def test_protected_lifecycle_changes_are_refused(up: Connection, sql: str, message: str) -> None:
    assert message in db_error(up, sql)
    assert lifecycle(up) == {"bars-v1": (False, True), "bars-v2": (True, False)}


def test_retire_is_one_way_and_one_active_per_kind(up: Connection) -> None:
    up.execute(
        text(
            "INSERT INTO dq.rule_sets (version, kind, description, definition) VALUES ('bars-v3', 'bars', 'draft', '{}')"
        )
    )
    # bars-v2 is active: a second active 'bars' version violates the partial unique index
    assert "uq_rule_sets_one_active" in db_error(
        up, "UPDATE dq.rule_sets SET activated_at = now() WHERE version = 'bars-v3'"
    )
    up.execute(text("UPDATE dq.rule_sets SET retired_at = now() WHERE version = 'bars-v2'"))
    up.execute(text("UPDATE dq.rule_sets SET activated_at = now() WHERE version = 'bars-v3'"))
    assert lifecycle(up) == {
        "bars-v1": (False, True),
        "bars-v2": (True, True),
        "bars-v3": (True, False),
    }
    # once retired, bars-v2 can never come back
    assert "cannot be changed or reactivated" in db_error(
        up, "UPDATE dq.rule_sets SET retired_at = NULL WHERE version = 'bars-v2'"
    )


# ---- downgrade guard ------------------------------------------------------------------------


def refused(conn: Connection, match: str) -> None:
    sp = conn.begin_nested()
    with pytest.raises(psycopg.Error, match=match):
        run_script(conn, DOWNGRADE)
    sp.rollback()
    assert {"rule_sets", "reviews"} <= set(inspect(conn).get_table_names(schema="dq"))
    assert "v_bar_admission" in inspect(conn).get_view_names(schema="curated")  # nothing dropped


EVENT = (
    "INSERT INTO dq.events (check_type, severity, message, details) VALUES "
    "('PRICE_ANOMALY', 'WARNING', 'test', CAST(:d AS jsonb))"
)
SCORE = (
    "INSERT INTO dq.quality_scores (source, data_category, window_start, window_end, score, components) "
    "VALUES ('yfinance', 'BAR', now() - interval '1 day', now(), 90, CAST(:d AS jsonb))"
)
BYPASS = "ALTER TABLE dq.rule_sets DISABLE TRIGGER trg_rule_sets_immutable"  # owner-only


@pytest.mark.parametrize(("setup", "match"), [
    # rule-set history / lifecycle
    ([("INSERT INTO dq.rule_sets (version, kind, description, definition) VALUES ('bars-v3', 'bars', 'x', '{}')", {})],
     "history or lifecycle changed"),
    ([("UPDATE dq.rule_sets SET retired_at = now() + interval '1 second' WHERE version = 'bars-v2'", {})],
     "history or lifecycle changed"),
    # owner-level tampering that bypasses the trigger is still caught by the downgrade
    ([(BYPASS, {}), ("UPDATE dq.rule_sets SET activated_at = created_at - interval '1 day' WHERE version = 'bars-v1'", {})],
     "history or lifecycle changed"),
    ([(BYPASS, {}), ("UPDATE dq.rule_sets SET activated_at = now() - interval '1 day' WHERE version = 'bars-v2'", {})],
     "history or lifecycle changed"),
    ([(BYPASS, {}), ("DELETE FROM dq.rule_sets WHERE version = 'bars-v1'", {})],
     "history or lifecycle changed"),
    # the rule versions have been used
    ([(EVENT, {"d": '{"rule_version": "bars-v2", "kind": "jump"}'})], "dq.events reference rule versions"),
    ([(EVENT, {"d": '{"rule_version": "bars-v1"}'})], "dq.events reference rule versions"),
    ([(SCORE, {"d": '{"rule_version": "bars-v2"}'})], "dq.quality_scores reference rule versions"),
    ([("INSERT INTO dq.maintenance_runs (run_id, operation, operator, reason, source, rule_version, snapshot_rows, snapshot_sha256) "
       "VALUES (gen_random_uuid(), 'APPLY_ADJUSTED_STATUS', 't', 't', 'yfinance', 'bars-v2', 0, repeat('0', 64))", {})],
     "dq.maintenance_runs contains data"),
])  # fmt: skip
def test_downgrade_refuses_once_rules_changed_or_used(
    up: Connection, setup: list[tuple[str, dict[str, str]]], match: str
) -> None:
    seed_instrument(up)
    for sql, params in setup:
        up.execute(text(sql), params)
    refused(up, match)


def test_downgrade_allowed_when_untouched_and_unused(up: Connection) -> None:
    # events without a rule version, or naming a version that is not in dq.rule_sets, are
    # not uses of the seeded rule sets
    up.execute(text(EVENT), {"d": '{"kind": "fetch"}'})
    up.execute(text(EVENT), {"d": '{"rule_version": "legacy-unversioned"}'})
    up.execute(text(SCORE), {"d": "{}"})
    run_script(up, DOWNGRADE)
    assert "rule_sets" not in inspect(up).get_table_names(schema="dq")
