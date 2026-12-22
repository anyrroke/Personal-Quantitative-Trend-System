"""Cross-phase point-in-time semantics (SYNTHETIC-DATA integration test; not real-market
validation): timezone-aware UTC everywhere, the meaning of known_at / published_at /
observation_date / period_end across Phase 5, 6 and 7, and the rule that data known later can
never change an earlier result anywhere in the chain."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from pqp.backtest.adapters import phase6_valuation_signals
from pqp.backtest.data import BenchmarkPoint, CorporateAction, SignalPoint
from pqp.backtest.record import build_record
from pqp.valuation.contract import Datum, point_in_time
from pqp.valuation.report import backtest_record, build_report
from tests.unit.phase6.fixtures import AS_OF, FY, NORMAL, d, scenarios
from tests.unit.phase7.fixtures import ZERO_COST, cfg, sessions

DAYS = sessions()
NAIVE = datetime(2026, 11, 13, 22)  # noqa: DTZ001 - deliberately naive


def test_naive_datetimes_are_refused_at_every_layer() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        point_in_time(NORMAL.input(), NAIVE)  # Phase 6
    with pytest.raises(ValueError, match="timezone-aware"):
        Datum(1.0, FY[2], NAIVE)  # Phase 6 datum
    with pytest.raises(ValueError, match="timezone-aware"):
        SignalPoint(1, "s", 1.0, DAYS[0], NAIVE)  # Phase 7 signal
    with pytest.raises(ValueError, match="timezone-aware"):
        CorporateAction(1, DAYS[0], "SPLIT", 2.0, NAIVE)  # Phase 7 P1-A
    with pytest.raises(ValueError, match="timezone-aware"):
        BenchmarkPoint(DAYS[0], 100.0, NAIVE)  # Phase 7 P1-B
    rec = backtest_record(build_report(NORMAL.view(), *scenarios())) | {"as_of": NAIVE.isoformat()}
    assert phase6_valuation_signals([rec], {"ZZVAL": 1}).rejected == (
        (0, "as_of is not timezone-aware"),)  # fmt: skip
    from pqp.backtest.engine import run_backtest
    from tests.unit.phase7.fixtures import ALWAYS, single_stock

    r = run_backtest(ALWAYS, single_stock([100.0] * 5), ZERO_COST, cfg(DAYS[0], DAYS[4]))
    with pytest.raises(ValueError, match="timezone-aware"):
        build_record(r, ALWAYS, ZERO_COST, cfg(DAYS[0], DAYS[4]), NAIVE)


def test_observation_date_after_the_decision_is_future_even_if_known_at_is_early() -> None:
    """V-15 seen from the chain: a price 'observed' tomorrow but stamped known today never
    reaches Phase 6 nor, through the record, Phase 7."""
    future_price = Datum(10.0, AS_OF.date() + timedelta(days=1), AS_OF - timedelta(hours=2),
                         AS_OF - timedelta(hours=1), "v1", "SYNTHETIC-TEST-DATA", AS_OF,
                         "VALID")  # fmt: skip
    inp = replace(NORMAL.input(), market={"price": future_price})
    v = point_in_time(inp, AS_OF)
    assert "market:price" in {e.field for e in v.excluded if e.reason == "FUTURE"}
    rec = backtest_record(build_report(v, *scenarios()))
    assert rec["price"] is None and rec["valuation_score"] is None
    assert not [s for s in phase6_valuation_signals([rec], {"ZZVAL": 1}).signals
                if s.name == "valuation.valuation_score"]  # fmt: skip


def test_period_end_and_published_semantics_reach_the_record() -> None:
    inp = NORMAL.input()
    periods = list(inp.periods)
    vals = dict(periods[2].values)
    vals["cash"] = d(300.0, FY[2], known=False)  # published_at only (no known_at)
    periods[2] = replace(periods[2], values=vals)
    rec = backtest_record(build_report(point_in_time(replace(inp, periods=periods), AS_OF),
                                       *scenarios()))  # fmt: skip
    assert rec["pit_status"] == "INCOMPLETE"
    res = phase6_valuation_signals([rec], {"ZZVAL": 1})
    assert res.signals == () and "INCOMPLETE" in res.rejected[0][1]


def test_future_known_revisions_never_change_earlier_results_across_the_chain() -> None:
    """Whatever a restatement known only after as_of says, the as_of valuation, the Phase 7
    signals built from it and a back-test on them are identical."""
    inp = NORMAL.input()

    def restated(value: float) -> dict[str, object]:
        periods = list(inp.periods)
        vals = dict(periods[2].values)
        vals["revenue"] = replace(vals["revenue"], value=value,
                                  known_at=AS_OF + timedelta(days=10),
                                  published_at=AS_OF + timedelta(days=10))  # fmt: skip
        periods[2] = replace(periods[2], values=vals)
        return backtest_record(build_report(point_in_time(replace(inp, periods=periods), AS_OF),
                                            *scenarios()))  # fmt: skip

    low, high = restated(1.0), restated(9_999_999.0)
    assert low == high  # the future-known figure is excluded, its value is irrelevant
    sig_low = phase6_valuation_signals([low], {"ZZVAL": 1}).signals
    assert sig_low == phase6_valuation_signals([high], {"ZZVAL": 1}).signals
    assert all(s.known_at == AS_OF for s in sig_low)
