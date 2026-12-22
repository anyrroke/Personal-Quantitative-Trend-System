"""RR-08 (missing news feed is never an all-clear R0) and RR-09 (the opportunity liquidity
input follows the R5-01 / R5-03 PIT and staleness rules). SYNTHETIC TEST DATA."""

from datetime import timedelta
from statistics import mean

from pqp.core.enums import Interval
from pqp.intelligence.mtf import analyse as mtf_analyse
from pqp.intelligence.opportunity import _liquidity
from pqp.intelligence.risk import RiskLevel, stock_risk
from tests.unit.phase5.series_helpers import AS_OF, daily, weekly, zigzag


def calm() -> tuple[object, object]:
    d = daily(zigzag(700, 100, 0.0015))
    return mtf_analyse({Interval.D1: d, Interval.W1: weekly(d)}, AS_OF), d


def test_rr_08_no_news_feed_lifts_an_all_clear_to_r1_with_a_reason() -> None:
    rep, d = calm()
    read, _, _ = stock_risk("ZZSYN", AS_OF, rep, d, events=())  # type: ignore[arg-type]
    assert read.level is RiskLevel.R0 and read.floor_reasons == ()  # feed read, nothing found
    blind, _, _ = stock_risk("ZZSYN", AS_OF, rep, d)  # type: ignore[arg-type]
    assert blind.level is RiskLevel.R1  # never R0 while event risk is unknown
    assert any("news feed unavailable" in r for r in blind.floor_reasons)


def test_rr_09_liquidity_ignores_stale_and_unfinished_bars() -> None:
    _, d = calm()
    fresh = _liquidity(d, AS_OF)  # type: ignore[arg-type]
    assert fresh is not None and fresh > 0
    assert _liquidity(d, AS_OF + timedelta(days=30)) is None  # type: ignore[arg-type]
    # the session of the last bar is still running -> that bar is not used (R5-01 rule)
    bars = d.bars  # type: ignore[attr-defined]
    assert fresh == mean(b.close * b.volume for b in bars[-20:])
    running = _liquidity(d, bars[-1].ts + timedelta(hours=1))  # type: ignore[arg-type]
    assert running == mean(b.close * b.volume for b in bars[-21:-1])
