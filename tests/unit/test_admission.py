# ruff: noqa: E501 - evidence fixtures read best on one line
"""Strategy data admission policy (pure logic)."""

from datetime import UTC, datetime

import pytest

from pqp.core.enums import Interval, PriceAdjustment, QualityStatus
from pqp.market_data.access import (
    Admission,
    DataRequest,
    Purpose,
    Review,
    ReviewDecision,
    allowed,
    classify,
)

T = datetime(2026, 11, 7, tzinfo=UTC)
V, S, INV, U = (
    QualityStatus.VALID,
    QualityStatus.SUSPECT,
    QualityStatus.INVALID,
    QualityStatus.UNCHECKED,
)


GOOD_EVIDENCE = {"type": "REGULATORY_FILING", "reference": "0001682852-26-000123"}


def review(decision: ReviewDecision, evidence: dict | None = None) -> Review:  # type: ignore[type-arg]
    return Review(
        decision, "analyst", T, GOOD_EVIDENCE if evidence is None else evidence, source="yfinance"
    )


FORMAL = (Purpose.SIGNAL, Purpose.BACKTEST)


def admitted(status: QualityStatus, purpose: Purpose, **kw: object) -> bool:
    a, _ = classify(
        status,
        is_final=kw.get("final", True),
        has_lineage=kw.get("lineage", True),  # type: ignore[arg-type]
        review=kw.get("review"),
    )  # type: ignore[arg-type]
    return allowed(a, purpose, include_quarantined=bool(kw.get("include_quarantined", False)))


@pytest.mark.parametrize("purpose", FORMAL)
def test_formal_purposes(purpose: Purpose) -> None:
    assert admitted(V, purpose)
    assert not admitted(S, purpose)
    assert not admitted(INV, purpose)
    assert not admitted(U, purpose)
    assert not admitted(V, purpose, final=False)
    assert not admitted(V, purpose, lineage=False)


def test_suspect_needs_evidenced_review() -> None:
    assert admitted(S, Purpose.SIGNAL, review=review(ReviewDecision.CONFIRMED_REAL))
    a, reason = classify(
        S, is_final=True, has_lineage=True, review=review(ReviewDecision.CONFIRMED_REAL, {})
    )
    assert a is Admission.QUARANTINED and "evidence invalid" in reason
    assert not admitted(S, Purpose.SIGNAL, review=review(ReviewDecision.NEEDS_SECOND_SOURCE))
    a, _ = classify(
        S, is_final=True, has_lineage=True, review=review(ReviewDecision.CONFIRMED_REAL)
    )
    assert a is Admission.ADMITTED_REVIEWED


def test_review_cannot_rescue_invalid_and_can_reject() -> None:
    assert not admitted(INV, Purpose.SIGNAL, review=review(ReviewDecision.CONFIRMED_REAL))
    a, _ = classify(
        V, is_final=True, has_lineage=True, review=review(ReviewDecision.CONFIRMED_ERROR)
    )
    assert a is Admission.REJECTED


def test_research_opt_in() -> None:
    assert not admitted(S, Purpose.RESEARCH)
    assert admitted(S, Purpose.RESEARCH, include_quarantined=True)
    assert admitted(U, Purpose.RESEARCH, include_quarantined=True)
    assert not admitted(INV, Purpose.RESEARCH, include_quarantined=True)
    assert not admitted(V, Purpose.RESEARCH, lineage=False, include_quarantined=True)


def test_forming_bars_only_for_intraday_research() -> None:
    assert admitted(V, Purpose.INTRADAY_RESEARCH, final=False)
    assert not admitted(V, Purpose.RESEARCH, final=False)
    assert not admitted(V, Purpose.SIGNAL, final=False)
    # a forming bar that is already INVALID is still rejected
    assert not admitted(INV, Purpose.INTRADAY_RESEARCH, final=False)


def test_display_shows_everything() -> None:
    assert all(admitted(s, Purpose.DISPLAY) for s in (V, S, INV, U))


def test_quarantine_opt_in_not_allowed_for_formal_requests() -> None:
    with pytest.raises(ValueError, match="research"):
        DataRequest(
            instrument_ids=(1,),
            interval=Interval.D1,
            price_basis=PriceAdjustment.SPLIT,
            source="yfinance",
            purpose=Purpose.BACKTEST,
            include_quarantined=True,
        )


def test_reasons_are_explicit() -> None:
    cases = {
        (V, True, True): "VALID",
        (S, True, True): "not reviewed",
        (U, True, True): "UNCHECKED",
        (INV, True, True): "INVALID",
        (V, False, True): "not final",
        (V, True, False): "lineage",
    }
    for (status, final, lineage), fragment in cases.items():
        _, reason = classify(status, is_final=final, has_lineage=lineage)
        assert fragment in reason


def _statements(sql: str) -> list[str]:
    """Upper-cased statement starts, comments removed."""
    lines = [line for line in sql.splitlines() if not line.lstrip().startswith("--")]
    return [line.strip().upper() for line in lines if line.strip()]


def test_migration_0004_proposal_is_additive_only() -> None:
    """The proposal must not alter or drop anything that exists in 0001-0003, never uses
    CASCADE, embeds the reviewed SQL verbatim, and is not loadable by alembic yet."""
    import ast
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    mig = root / "docs" / "migrations" / "0004"
    up_raw = (mig / "upgrade.sql").read_text()
    down_raw = (mig / "downgrade.sql").read_text()
    up = _statements(up_raw)
    forbidden = re.compile(r"^(ALTER|DROP|DELETE|TRUNCATE|UPDATE)\b")
    assert not [line for line in up if forbidden.match(line)]
    assert not [line for line in up if "INSERT INTO" in line and "DQ.RULE_SETS" not in line]
    assert not any("CASCADE" in line for line in up + _statements(down_raw))
    dropped = {
        line.split()[-1].rstrip(";") for line in _statements(down_raw) if line.startswith("DROP")
    }
    assert dropped == {
        "CURATED.V_BAR_ADMISSION", "DQ.STATUS_SNAPSHOT_ROWS", "DQ.MAINTENANCE_RUNS",
        "DQ.ADMISSION_MANIFESTS", "DQ.RULE_SETS", "DQ.PQP_RULE_SET_IMMUTABLE()", "DQ.REVIEWS",
        "DQ.PQP_VALIDATE_REVIEW()", "MD.BARS", "MD.PQP_REQUIRE_BARS_WRITE_LOCK()",
    }  # fmt: skip
    # the only statement on an existing table: the write-lock trigger on md.bars
    assert [ln for ln in up if " ON MD.BARS" in ln] == [
        "CREATE TRIGGER TRG_05_REQUIRE_WRITE_LOCK BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE ON MD.BARS"
    ]
    # no hard-coded activation timestamps (e.g. '2026-11-07 11:30:00+00')
    assert not re.search(r"'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}", "\n".join(up))
    draft = ast.parse((mig / "0004_reviews_rules_admission.py.draft").read_text())
    consts: dict[str, object] = {}
    for n in draft.body:
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant):
            consts.update({t.id: n.value.value for t in n.targets if isinstance(t, ast.Name)})
        elif (
            isinstance(n, ast.AnnAssign)
            and isinstance(n.target, ast.Name)
            and isinstance(n.value, ast.Constant)
        ):
            consts[n.target.id] = n.value.value
    assert consts["UPGRADE_SQL"] == up_raw and consts["DOWNGRADE_SQL"] == down_raw
    assert consts["down_revision"] == "0003"
    assert not list((root / "alembic" / "versions").glob("0004_*.py"))


@pytest.mark.parametrize(("decision", "evidence", "ok"), [
    (ReviewDecision.CONFIRMED_REAL, {"type": "REGULATORY_FILING", "reference": "0001682852-26-000123"}, True),
    (ReviewDecision.CONFIRMED_REAL, {"type": "REGULATORY_FILING", "reference": "8-K Aug 2026"}, False),
    (ReviewDecision.CONFIRMED_REAL, {"type": "SECOND_SOURCE", "reference": "fmp daily close",
                                     "source": "fmp", "observed": {"close": "174.38"}}, True),
    (ReviewDecision.CONFIRMED_REAL, {"type": "SECOND_SOURCE", "reference": "self", "source": "yfinance",
                                     "observed": {"close": 1}}, False),
    (ReviewDecision.CONFIRMED_REAL, {"type": "SECOND_SOURCE", "reference": "fmp", "source": "fmp"}, False),
    (ReviewDecision.CONFIRMED_REAL, {"type": "SECOND_SOURCE", "reference": "zz", "source": "nope",
                                     "observed": {"close": 1}}, False),
    (ReviewDecision.CONFIRMED_REAL, {"type": "PRESS_RELEASE", "reference": "https://investors.example/pr"}, True),
    (ReviewDecision.CONFIRMED_REAL, {"type": "PRESS_RELEASE", "reference": "http://insecure"}, False),
    (ReviewDecision.CONFIRMED_REAL, {"type": "MANUAL_NOTE", "reference": "looks fine"}, False),
    (ReviewDecision.CONFIRMED_REAL, {"reference": "no type"}, False),
    (ReviewDecision.CONFIRMED_REAL, {}, False),
    (ReviewDecision.CONFIRMED_ERROR, {"type": "VENDOR_CORRECTION", "reference": "yahoo ticket 123"}, True),
    (ReviewDecision.CONFIRMED_ERROR, {}, False),
    (ReviewDecision.NEEDS_SECOND_SOURCE, {}, True),
    (ReviewDecision.NEEDS_SECOND_SOURCE, {"type": "MANUAL_NOTE", "reference": "check with FMP"}, True),
    (ReviewDecision.NEEDS_SECOND_SOURCE, {"type": "MANUAL_NOTE", "reference": "x"}, False),
])  # fmt: skip
def test_validate_evidence(decision: ReviewDecision, evidence: dict, ok: bool) -> None:  # type: ignore[type-arg]
    from pqp.market_data.access import validate_evidence

    known = frozenset({"yfinance", "fmp", "longbridge", "sec_edgar"})
    problems = validate_evidence(decision, evidence, "yfinance", known)
    assert (problems == []) is ok, problems


def test_generated_migration_files_are_in_sync() -> None:
    """docs/migrations/0004 must be exactly what scripts/gen_migration_0004.py produces."""
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "gen0004", root / "scripts" / "gen_migration_0004.py"
    )
    assert spec and spec.loader
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    mig = root / "docs" / "migrations" / "0004"
    assert (mig / "upgrade.sql").read_text() == gen.UPGRADE
    assert (mig / "downgrade.sql").read_text() == gen.DOWNGRADE
    assert (mig / "0004_reviews_rules_admission.py.draft").read_text() == gen.DRAFT
    assert (mig / "roles.sql").read_text() == gen.ROLES
    assert (mig / "grants.sql").read_text() == gen.GRANTS
    assert (mig / "revoke.sql").read_text() == gen.REVOKE
