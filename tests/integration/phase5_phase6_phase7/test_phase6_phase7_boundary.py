"""Phase 6 -> Phase 7 safety boundary (SYNTHETIC-DATA integration test; not real-market
validation). Phase 6 V-15 / V-16 are still awaiting the second independent review, so Phase 6
valuation signals must stay UNVERIFIED and DISABLED by default in every Phase 7 path."""

import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from pqp.backtest.adapters import FIELDS, phase6_valuation_signals
from pqp.backtest.data import Dataset, SignalPoint
from pqp.backtest.engine import run_backtest
from pqp.backtest.record import build_record
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.backtest.types import (
    PHASE6_DEFAULT,
    PHASE6_REVIEW_STATUS,
    PHASE6_SOURCE_PREFIX,
    Trust,
)
from pqp.valuation.contract import Datum, point_in_time
from pqp.valuation.report import backtest_record, build_report
from pqp.valuation.scenarios import Scenario
from pqp.valuation.types import Status
from tests.unit.phase6.fixtures import AS_OF, FY, NORMAL, scenarios
from tests.unit.phase7.fixtures import ZERO_COST, cfg, close_ts, momentum_spec, sessions, world

DAYS = sessions()
IDS = {"ZZVAL": 1}
RUN_AS_OF = datetime(2026, 11, 27, tzinfo=UTC)
VAL_RULE = StrategySpec("ZZ-VAL", "1", (Rule("valuation.valuation_score", ">", 0.0),), None, 2,
                        21)  # fmt: skip


def phase6_record(*, at: datetime = AS_OF, **override: Any) -> dict[str, object]:
    rec = backtest_record(build_report(NORMAL.view(at), *scenarios()))
    return rec | override


def valuation_world(records: list[dict[str, object]]) -> tuple[Dataset, int]:
    """world(n=2) plus Phase 6 signals for instrument 1 re-dated into the back-test window."""
    w = world(n=2)
    res = phase6_valuation_signals(records, IDS)
    moved = [replace(s, observation_date=DAYS[k], known_at=close_ts(DAYS[k]))
             for k in (5, 40, 80) for s in res.signals]  # fmt: skip
    data = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, list(w.signals) + moved,
                   w.actions, w.benchmark)  # fmt: skip
    return data, len(res.signals)


def test_phase6_record_enters_phase7_only_as_unverified() -> None:
    rec = phase6_record()
    assert rec["status"] == "OK" and rec["pit_status"] == "COMPLETE"
    res = phase6_valuation_signals([rec], IDS)
    assert res.review_status == PHASE6_REVIEW_STATUS == "PENDING_SECOND_INDEPENDENT_REVIEW"
    assert res.signals and res.rejected == ()
    for s in res.signals:
        assert s.trust is Trust.UNVERIFIED and s.source.startswith(PHASE6_SOURCE_PREFIX)
        assert s.name.removeprefix("valuation.") in FIELDS
        assert s.known_at == AS_OF and s.observation_date == AS_OF.date()


def test_disabled_by_default_and_visible_in_the_record() -> None:
    data, n = valuation_world([phase6_record()])
    assert n > 0
    r = run_backtest(VAL_RULE, data, ZERO_COST, cfg(DAYS[0], DAYS[150]))
    assert not r.orders and not r.unverified_inputs_used and r.pit["unverified_ignored"] > 0
    rec = build_record(r, VAL_RULE, ZERO_COST, cfg(DAYS[0], DAYS[150]), RUN_AS_OF)
    gate = rec["sections"]["4_data_completeness"]["unverified_inputs"]  # type: ignore[index]
    assert gate["allowed_by_strategy"] is False and gate["used"] is False
    assert gate["reads_ignored"] == r.pit["unverified_ignored"]
    assert gate["phase6_valuation_default"] == PHASE6_DEFAULT == "DISABLED"
    assert gate["phase6_valuation_review_status"] == PHASE6_REVIEW_STATUS
    assert rec["strategy"]["snapshot"]["allow_unverified"] is False  # type: ignore[index]


def test_explicit_enable_is_marked_untrusted_never_silently_trusted() -> None:
    data, _ = valuation_world([phase6_record()])
    on = replace(VAL_RULE, allow_unverified=True)
    r = run_backtest(on, data, ZERO_COST, cfg(DAYS[0], DAYS[150]))
    assert r.orders and r.unverified_inputs_used
    assert any(w.startswith("UNVERIFIED_INPUTS") for w in r.warnings)
    rec = build_record(r, on, ZERO_COST, cfg(DAYS[0], DAYS[150]), RUN_AS_OF)
    sec = rec["sections"]["4_data_completeness"]  # type: ignore[index]
    assert sec["unverified_inputs_used"] is True
    assert sec["unverified_inputs"]["phase6_valuation_trust"] == "UNVERIFIED"
    assert on.fingerprint() != VAL_RULE.fingerprint()  # the switch is part of the identity


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"mode": "CURRENT"}, "not a HISTORICAL-mode valuation"),
        ({"pit_status": "INCOMPLETE"}, "pit_status INCOMPLETE is not COMPLETE"),
        ({"pit_status": "UNPROVEN"}, "pit_status UNPROVEN is not COMPLETE"),
        ({"as_of": "2026-11-13T22:00:00"}, "as_of is not timezone-aware"),
        ({"as_of": "yesterday"}, "invalid as_of"),
        ({"symbol": "ZZUNKNOWN"}, "unknown symbol"),
    ],
)
def test_incomplete_or_invalid_phase6_records_are_refused(override: dict[str, object],
                                                          reason: str) -> None:  # fmt: skip
    res = phase6_valuation_signals([phase6_record() | override], IDS)
    assert res.signals == () and res.rejected == ((0, reason),)


def test_non_finite_phase6_values_never_reach_phase7() -> None:
    values = (math.nan, math.inf, -math.inf, math.nan, math.inf)
    bad = phase6_record() | dict(zip(FIELDS, values, strict=True))
    assert phase6_valuation_signals([bad], IDS).signals == ()


def test_v22_extreme_fundamentals_never_reach_phase7_as_nan() -> None:
    """Phase 6 V-22 (FIXED 2026-11-27, pending independent review): extreme but finite inputs
    used to give an OK report whose fundamentals_quality was NaN. Now the score is not computed
    (None, status INVALID_INPUT, flagged); no NaN reaches the record, and the Phase 7 adapter
    emits no fundamentals signal. Every other field still enters only as UNVERIFIED."""
    inp = NORMAL.input()
    periods = list(inp.periods)
    vals = dict(periods[2].values)
    fy = periods[2].values["revenue"]
    for k, v in (("total_debt", 1e308), ("cash", -1e308), ("ebit", 1e308),
                 ("operating_income", 1e308), ("depreciation_amortization", 1e308)):  # fmt: skip
        vals[k] = replace(fy, value=v)
    vals["ebitda"] = Datum(None, FY[2])
    periods[2] = replace(periods[2], values=vals)
    view = point_in_time(replace(inp, periods=periods), AS_OF)
    rep = build_report(
        view,
        Scenario("BEAR", None, ("pe", 4.0)),
        Scenario("BASE", None, ("pe", 5.0)),
        Scenario("BULL", None, ("pe", 6.0)),
    )
    rec = backtest_record(rep)
    assert rep.status is Status.OK and rec["fundamentals_quality"] is None
    assert rec["fundamentals_quality_status"] == "INVALID_INPUT"
    assert any(f.startswith("NON_FINITE_RESULT:fundamentals") for f in rep.flags)
    assert all(not isinstance(v, float) or math.isfinite(v) for v in rec.values())
    res = phase6_valuation_signals([rec], IDS)
    names = {s.name for s in res.signals}
    assert "valuation.fundamentals_quality" not in names and names
    assert all(math.isfinite(s.value) and s.trust is Trust.UNVERIFIED for s in res.signals)


def test_no_alternate_path_launders_a_valuation_into_a_trusted_input() -> None:
    d0 = DAYS[0]
    for kw in ({"source": "phase6-valuation:valuation-v1"}, {"source": "relabelled"},
               {"source": "relabelled", "trust": "VERIFIED"}):  # fmt: skip
        args: dict[str, Any] = {"trust": Trust.VERIFIED, **kw}
        with pytest.raises(ValueError, match="Phase 6"):
            SignalPoint(1, "valuation.valuation_score", 80.0, d0, close_ts(d0), None, "v1",
                        **args)  # fmt: skip
    with pytest.raises(ValueError, match="bool"):
        replace(VAL_RULE, allow_unverified="false")  # type: ignore[arg-type]
    data, _ = valuation_world([phase6_record()])
    for spec in (replace(VAL_RULE, allow_incomplete_pit=True),
                 replace(VAL_RULE, rank_by="valuation.valuation_score")):  # fmt: skip
        lax = cfg(DAYS[0], DAYS[150], allow_incomplete_actions=True,
                  allow_incomplete_benchmark=True)  # fmt: skip
        r = run_backtest(spec, data, ZERO_COST, lax)
        assert not r.orders and not r.unverified_inputs_used


def test_unverified_string_from_json_stays_unverified() -> None:
    p = SignalPoint(1, "valuation.valuation_score", 80.0, DAYS[0], close_ts(DAYS[0]), None, "v1",
                    "phase6-valuation:valuation-v1", "UNVERIFIED")  # type: ignore[arg-type]  # fmt: skip
    assert p.trust is Trust.UNVERIFIED
    w = world(n=1)
    data = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, [p])
    q = data.query(1, ["valuation.valuation_score"], close_ts(DAYS[3]))
    assert q.values == {} and q.unverified_ignored == 1


def test_verified_signals_run_unchanged_next_to_disabled_valuation() -> None:
    base = world(n=2)
    with_val, _ = valuation_world([phase6_record()])
    a = run_backtest(momentum_spec(), base, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    b = run_backtest(momentum_spec(), with_val, ZERO_COST, cfg(DAYS[0], DAYS[200]))
    assert a.equity == b.equity and a.orders == b.orders and a.metrics == b.metrics
    assert b.pit["unverified_ignored"] == 0 and not b.unverified_inputs_used
    assert a.data_fingerprint != b.data_fingerprint  # the extra inputs are still on record


def test_phase6_pit_boundary_survives_the_adapter() -> None:
    """A valuation is visible in Phase 7 only from its own as_of (known_at = as_of), never
    earlier - and a future-dated record (as_of after the back-test) never appears."""
    early = phase6_record(at=datetime(2025, 3, 1, 22, tzinfo=UTC))
    later = phase6_record(at=AS_OF + timedelta(days=1))
    res = phase6_valuation_signals([early, later], IDS)
    on = replace(VAL_RULE, allow_unverified=True)
    w = world(n=1, days=[d for d in sessions(date(2025, 1, 2), date(2025, 6, 30))])
    data = Dataset(w.calendar_code, w.bars, w.instruments, w.universe, list(res.signals))
    days = sessions(date(2025, 1, 2), date(2025, 6, 30))
    r = run_backtest(replace(on, rebalance_every=1, max_positions=1), data, ZERO_COST,
                     cfg(days[0], days[-1]))  # fmt: skip
    first = min(o.session for o in r.orders)
    assert first > "2025-03-03"  # decided at the first close after 2025-03-01 22:00Z, filled next
    assert {p.known_at.year for p in res.signals} == {2025, 2026}  # type: ignore[union-attr]
    assert r.pit["future_rejected"] > 0  # the 2026 valuation exists but is never visible in 2025
