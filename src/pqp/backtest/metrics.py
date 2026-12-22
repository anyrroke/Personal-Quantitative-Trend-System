"""Back-test metrics and significance (Phase 7). A metric that cannot be computed honestly is
None (never 0, never infinity): e.g. Sharpe with zero volatility or fewer than 2 returns,
profit factor without losing trades, Calmar without a drawdown, benchmark-relative return
without benchmark data.

Daily returns r_t from the equity curve; N = periods per year (252).
    total_return = E_T / E_0 - 1;  CAGR = (E_T / E_0)^(N / n) - 1
    volatility = stdev(r) * sqrt(N);  Sharpe = mean(r - rf/N) / stdev(r) * sqrt(N)
    Sortino = mean(r - rf/N) / downside_dev * sqrt(N), downside_dev = sqrt(mean(min(r,0)^2))
    max_drawdown = min_t (E_t / max_{s<=t} E_s - 1);  Calmar = CAGR / |max_drawdown|
    t-stat of the mean daily return = mean / (stdev / sqrt(n)); p-value two-sided (normal
    approximation); Bonferroni-adjusted p = min(1, p * trials) for multiple testing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from math import erfc, sqrt
from statistics import mean, stdev

from pqp.backtest.types import PERIODS_PER_YEAR, finite

MIN_OBS_FOR_SIGNIFICANCE = 252  # below: SMALL_SAMPLE
MIN_TRADES = 30


@dataclass(frozen=True, slots=True)
class TradeRecord:
    instrument_id: int
    symbol: str | None
    entry_date: str
    exit_date: str
    shares: float
    pnl: float  # net of costs, incl. dividends received while held
    holding_sessions: int
    exit_reason: str  # SIGNAL / DELISTED / END


@dataclass(frozen=True, slots=True)
class Metrics:
    observations: int
    total_return: float | None
    cagr: float | None
    volatility: float | None
    sharpe: float | None
    sortino: float | None
    max_drawdown: float | None
    calmar: float | None
    win_rate: float | None
    profit_factor: float | None
    avg_win: float | None
    avg_loss: float | None
    exposure: float | None
    turnover: float | None  # traded notional / average equity, annualised
    trade_count: int
    avg_holding_sessions: float | None
    benchmark_total_return: float | None
    relative_return: float | None  # strategy total return - benchmark total return
    t_stat: float | None
    p_value: float | None
    p_value_bonferroni: float | None
    trials: int
    flags: tuple[str, ...]


def _f(x: float | None) -> float | None:
    return x if x is not None and finite(x) else None


def returns_of(equity: Sequence[float]) -> list[float]:
    return [equity[i] / equity[i - 1] - 1 for i in range(1, len(equity)) if equity[i - 1] > 0]


def max_drawdown(equity: Sequence[float]) -> float | None:
    if len(equity) < 2:
        return None
    peak, mdd = equity[0], 0.0
    for e in equity:
        peak = max(peak, e)
        if peak > 0:
            mdd = min(mdd, e / peak - 1)
    return mdd


def compute(equity: Sequence[float], trades: Sequence[TradeRecord],
            exposures: Sequence[float] = (), traded_notional: float = 0.0,
            benchmark: Sequence[float] | None = None, risk_free: float = 0.0,
            trials: int = 1) -> Metrics:  # fmt: skip
    flags: list[str] = []
    n = len(equity) - 1
    r = returns_of(equity)
    tr = equity[-1] / equity[0] - 1 if len(equity) >= 2 and equity[0] > 0 else None
    cagr = None
    if tr is not None and n > 0 and equity[-1] > 0:
        cagr = (equity[-1] / equity[0]) ** (PERIODS_PER_YEAR / n) - 1
    vol = sharpe = sortino = t = p = pb = None
    if len(r) >= 2:
        sd = stdev(r)
        vol = sd * sqrt(PERIODS_PER_YEAR)
        ex = mean(r) - risk_free / PERIODS_PER_YEAR
        if sd > 0:
            sharpe = ex / sd * sqrt(PERIODS_PER_YEAR)
            t = mean(r) / (sd / sqrt(len(r)))
            p = erfc(abs(t) / sqrt(2))
            pb = min(1.0, p * max(trials, 1))
        dd = sqrt(mean([min(x, 0.0) ** 2 for x in r]))
        if dd > 0:
            sortino = ex / dd * sqrt(PERIODS_PER_YEAR)
    else:
        flags.append("TOO_FEW_RETURNS")
    mdd = max_drawdown(equity)
    calmar = cagr / abs(mdd) if cagr is not None and mdd is not None and mdd < 0 else None
    pnls = [x.pnl for x in trades]
    wins, losses = [x for x in pnls if x > 0], [x for x in pnls if x < 0]
    win_rate = len(wins) / len(pnls) if pnls else None
    pf = sum(wins) / -sum(losses) if losses else None
    if pnls and not losses:
        flags.append("NO_LOSING_TRADES (profit factor undefined)")
    avg_eq = mean(equity) if equity else None
    years = n / PERIODS_PER_YEAR if n > 0 else None
    turnover = (traded_notional / avg_eq / years) if avg_eq and years else None
    bench_tr = rel = None
    if benchmark is not None and len(benchmark) >= 2 and benchmark[0] > 0:
        bench_tr = benchmark[-1] / benchmark[0] - 1
        rel = tr - bench_tr if tr is not None else None
    elif benchmark is not None:
        flags.append("BENCHMARK_INSUFFICIENT")
    if n < MIN_OBS_FOR_SIGNIFICANCE:
        flags.append(f"SMALL_SAMPLE: {n} sessions < {MIN_OBS_FOR_SIGNIFICANCE}")
    if len(trades) < MIN_TRADES:
        flags.append(f"FEW_TRADES: {len(trades)} < {MIN_TRADES}")
    if trials > 1:
        flags.append(f"MULTIPLE_TESTING: {trials} configurations tried (Bonferroni p reported)")
    return Metrics(
        n, _f(tr), _f(cagr), _f(vol), _f(sharpe), _f(sortino), _f(mdd), _f(calmar), _f(win_rate),
        _f(pf), _f(mean(wins)) if wins else None, _f(mean(losses)) if losses else None,
        _f(mean(exposures)) if exposures else None, _f(turnover), len(trades),
        _f(mean([x.holding_sessions for x in trades])) if trades else None, _f(bench_tr),
        _f(rel), _f(t), _f(p), _f(pb), trials, tuple(flags),
    )  # fmt: skip
