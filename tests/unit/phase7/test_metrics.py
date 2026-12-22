"""Phase 7 metrics (hand-checked values on SYNTHETIC equity curves)."""

from math import erfc, sqrt
from statistics import mean, stdev

import pytest

from pqp.backtest.metrics import TradeRecord, compute, max_drawdown, returns_of


def tr(pnl: float, hold: int = 5) -> TradeRecord:
    return TradeRecord(1, "ZZ", "2022-01-03", "2022-01-10", 10.0, pnl, hold, "SIGNAL")


EQ = [100.0, 110.0, 99.0, 108.9, 120.0]


def test_core_return_and_risk_metrics() -> None:
    m = compute(EQ, [])
    r = returns_of(EQ)
    assert m.total_return == pytest.approx(0.2)
    assert m.cagr == pytest.approx(1.2 ** (252 / 4) - 1)
    assert m.volatility == pytest.approx(stdev(r) * sqrt(252))
    assert m.sharpe == pytest.approx(mean(r) / stdev(r) * sqrt(252))
    dd = sqrt(mean([min(x, 0) ** 2 for x in r]))
    assert m.sortino == pytest.approx(mean(r) / dd * sqrt(252))
    assert m.max_drawdown == pytest.approx(99 / 110 - 1)
    assert m.calmar == pytest.approx(m.cagr / abs(m.max_drawdown))  # type: ignore[operator,arg-type]


def test_trade_metrics() -> None:
    m = compute(EQ, [tr(10), tr(-5), tr(20, 3), tr(-15, 7)])
    assert m.win_rate == 0.5 and m.profit_factor == pytest.approx(30 / 20)
    assert m.avg_win == 15 and m.avg_loss == -10 and m.trade_count == 4
    assert m.avg_holding_sessions == 5


def test_undefined_metrics_are_none_not_infinite() -> None:
    m = compute([100.0, 101.0, 102.0], [tr(5)])
    assert m.profit_factor is None and m.sortino is None  # no losses / no down days
    assert any("NO_LOSING_TRADES" in f for f in m.flags)
    flat = compute([100.0] * 5, [])
    assert flat.sharpe is None and flat.calmar is None and flat.win_rate is None
    one = compute([100.0], [])
    assert one.total_return is None and one.volatility is None
    assert "TOO_FEW_RETURNS" in one.flags


def test_significance_and_multiple_testing() -> None:
    r = returns_of(EQ)
    t = mean(r) / (stdev(r) / sqrt(len(r)))
    m = compute(EQ, [], trials=20)
    assert m.t_stat == pytest.approx(t) and m.p_value == pytest.approx(erfc(abs(t) / sqrt(2)))
    assert m.p_value_bonferroni == pytest.approx(min(1.0, m.p_value * 20))  # type: ignore[operator]
    assert any("MULTIPLE_TESTING" in f for f in m.flags)
    assert any("SMALL_SAMPLE" in f for f in m.flags) and any("FEW_TRADES" in f for f in m.flags)


def test_exposure_turnover_benchmark() -> None:
    m = compute(EQ, [], exposures=[0.5, 1.0, 0.0, 1.0, 0.5], traded_notional=200.0,
                benchmark=[50.0, 55.0, 52.0, 53.0, 55.0])  # fmt: skip
    assert m.exposure == pytest.approx(0.6)
    assert m.turnover == pytest.approx(200 / mean(EQ) / (4 / 252))
    assert m.benchmark_total_return == pytest.approx(0.1)
    assert m.relative_return == pytest.approx(0.1)
    bad = compute(EQ, [], benchmark=[50.0])
    assert bad.relative_return is None and "BENCHMARK_INSUFFICIENT" in bad.flags


def test_max_drawdown_edge_cases() -> None:
    assert max_drawdown([100.0]) is None and max_drawdown([1.0, 2.0, 3.0]) == 0.0
    assert max_drawdown([100.0, 50.0, 200.0, 100.0]) == pytest.approx(-0.5)
