"""6 CTA back-test (`cta-bt-v1`): daily, multi-symbol, long / short, SIMULATED.

Timeline for every session d (no look-ahead):
  1. open of d    orders decided at the close of d-1 fill at the OPEN of d through the
                  Phase 7 cost model (commission, slippage, half spread, square-root market
                  impact, max participation of the session volume);
  2. during d     a held position whose stop is crossed exits: at the OPEN if the open already
                  gapped through the stop (gap risk), otherwise at the stop level;
  3. close of d   equity is marked; signals use bars <= d only; new target weights (sizing,
                  regime scale, gross / net caps) become orders for the next open if they
                  differ from the holding by more than `rebalance_band`; stops trail at
                  close -/+ stop_atr x ATR.
Short positions pay `short_borrow_bps` a year. Prices are total-return adjusted (dividends
inside the price), so no separate dividend cash flow is booked.

Modes: ensemble (the CTA view), one family alone (momentum / moving_average / breakout /
vol_trend), buy_hold (equal weight, bought on the first day, never traded) and sma_cross (the
platform's technical-page rule: long while SMA50 > SMA200, equal weight, no stops)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pqp.backtest.costs import CostModel, simulate_fill
from pqp.backtest.metrics import Metrics, TradeRecord, compute
from pqp.factors.indicators import sma
from pqp.strategies.cta import ensemble
from pqp.strategies.cta.config import CtaConfig
from pqp.strategies.cta.data_adapter import Series
from pqp.strategies.cta.position_sizing import adv_dollars, size

VERSION = "cta-bt-v1"
MODES = ("ensemble", "momentum", "moving_average", "breakout", "vol_trend", "buy_hold", "sma_cross")
DEFAULT_COSTS = CostModel(
    "cta-default",
    "cost-v1",
    commission_bps=1.0,
    slippage_bps=5.0,
    half_spread_bps=2.0,
    impact_coeff=0.1,
    max_participation=0.05,
)


@dataclass(slots=True)
class _Pos:
    shares: float = 0.0
    stop: float | None = None
    entry_day: date | None = None
    entry_index: int = 0
    trade_cash: float = 0.0  # cash flows of the open trade (incl. costs)


@dataclass(slots=True)
class BacktestOut:
    mode: str
    symbols: tuple[str, ...]
    days: list[date] = field(default_factory=list)
    equity: list[float] = field(default_factory=list)
    gross: list[float] = field(default_factory=list)
    net: list[float] = field(default_factory=list)
    trades: list[TradeRecord] = field(default_factory=list)
    traded_notional: float = 0.0
    costs_paid: float = 0.0
    borrow_paid: float = 0.0
    stop_exits: int = 0
    gap_stop_exits: int = 0
    liquidity_limited_fills: int = 0
    flags: list[str] = field(default_factory=list)
    metrics: Metrics | None = None

    def time_in_market(self) -> float | None:
        return (sum(1 for g in self.gross if g > 1e-9) / len(self.gross)) if self.gross else None

    def summary(self) -> dict[str, Any]:
        m = self.metrics
        return {
            "mode": self.mode,
            "symbols": list(self.symbols),
            "start": self.days[0].isoformat() if self.days else None,
            "end": self.days[-1].isoformat() if self.days else None,
            "sessions": len(self.days),
            "cagr": m.cagr if m else None,
            "sharpe": m.sharpe if m else None,
            "sortino": m.sortino if m else None,
            "calmar": m.calmar if m else None,
            "max_drawdown": m.max_drawdown if m else None,
            "volatility": m.volatility if m else None,
            "total_return": m.total_return if m else None,
            "win_rate": m.win_rate if m else None,
            "profit_factor": m.profit_factor if m else None,
            "avg_holding_sessions": m.avg_holding_sessions if m else None,
            "turnover": m.turnover if m else None,
            "exposure": m.exposure if m else None,
            "time_in_market": self.time_in_market(),
            "trades": len(self.trades),
            "costs_paid": self.costs_paid,
            "borrow_paid": self.borrow_paid,
            "stop_exits": self.stop_exits,
            "gap_stop_exits": self.gap_stop_exits,
            "liquidity_limited_fills": self.liquidity_limited_fills,
            "flags": [*self.flags, *(m.flags if m else ())],
        }


def _signal(mode: str, s: Series, blocks: dict[str, Any], cfg: CtaConfig) -> list[float | None]:
    if mode == "ensemble":
        return ensemble.composite_series(blocks, cfg)
    if mode in ensemble.DAILY_FAMILIES:
        return list(blocks["families"][mode])
    raise ValueError(mode)


def run(
    series: Mapping[str, Series],
    cfg: CtaConfig,
    mode: str = "ensemble",
    costs: CostModel = DEFAULT_COSTS,
    start: date | None = None,
    end: date | None = None,
    blocks: Mapping[str, dict[str, Any]] | None = None,
    signals: Mapping[str, Sequence[float | None]] | None = None,
) -> BacktestOut:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    syms = tuple(sorted(series))
    out = BacktestOut(mode, syms)
    if not syms:
        out.flags.append("NO_SYMBOLS")
        return out
    blk = {
        s: (blocks[s] if blocks and s in blocks else ensemble.daily_blocks(series[s], cfg))
        for s in syms
    }
    idx: dict[str, dict[date, int]] = {
        s: {(b.day or b.ts.date()): i for i, b in enumerate(series[s].bars)} for s in syms
    }
    sig: dict[str, list[float | None]] = {}
    for s in syms:
        if mode in ("buy_hold", "sma_cross"):
            continue
        sig[s] = (
            list(signals[s]) if signals and s in signals else _signal(mode, series[s], blk[s], cfg)
        )
    sma_f = {s: sma(series[s].closes, 50) for s in syms} if mode == "sma_cross" else {}
    sma_s = {s: sma(series[s].closes, 200) for s in syms} if mode == "sma_cross" else {}
    all_days = sorted({d for s in syms for d in idx[s]})
    first_ok = {
        s: (
            series[s].bars[min(cfg.warmup, len(series[s]) - 1)].day
            or series[s].bars[min(cfg.warmup, len(series[s]) - 1)].ts.date()
        )
        for s in syms
        if len(series[s])
    }
    begin = max([start or all_days[0], min(first_ok.values())])
    days = [d for d in all_days if d >= begin and (end is None or d <= end)]
    cash = cfg.initial_equity
    pos = {s: _Pos() for s in syms}
    pending: dict[str, float] = {}  # symbol -> target shares for the next open
    n_sym = len(syms)
    last_close: dict[str, float] = {}
    last_i: dict[str, int] = {}
    bought: set[str] = set()
    blocked: dict[str, int] = {}  # after a stop: no re-entry in that direction until it resets
    uses_stops = mode not in ("buy_hold", "sma_cross")

    def close_trade(s: str, d: date, i: int, reason: str) -> None:
        p = pos[s]
        if p.entry_day is not None:
            out.trades.append(
                TradeRecord(
                    0,
                    s,
                    p.entry_day.isoformat(),
                    d.isoformat(),
                    0.0,
                    p.trade_cash,
                    i - p.entry_index,
                    reason,
                )
            )
        pos[s] = _Pos()

    def fill(
        s: str, d: date, i: int, delta: float, ref: float, vol: float | None, reason: str
    ) -> float:
        nonlocal cash
        side = 1 if delta > 0 else -1
        f = simulate_fill(costs, side, abs(delta), ref, vol)
        if f.liquidity_limited:
            out.liquidity_limited_fills += 1
        if f.shares <= 0:
            return 0.0
        q = side * f.shares
        flow = -q * f.price - f.commission
        cash += flow
        out.traded_notional += abs(q) * f.price
        out.costs_paid += f.cost
        p = pos[s]
        before = p.shares
        if before == 0 or before * (before + q) < 0:  # opening (or flip handled by caller)
            p.entry_day, p.entry_index, p.trade_cash = d, i, 0.0
        p.shares = before + q
        p.trade_cash += flow
        if abs(p.shares) < 1e-9:
            close_trade(s, d, i, reason)
        return q

    for d in days:
        # 1) open: pending orders, then 2) stops
        for s in syms:
            i = idx[s].get(d)
            if i is None:
                continue
            b = series[s].bars[i]
            tgt = pending.pop(s, None)
            p = pos[s]
            if tgt is not None:
                delta = tgt - p.shares
                if p.shares != 0 and tgt * p.shares < 0:  # flip: close first, then open
                    fill(s, d, i, -p.shares, b.open, b.volume, "SIGNAL_REVERSE")
                    delta = tgt
                if abs(delta) > 1e-9:
                    fill(s, d, i, delta, b.open, b.volume, "SIGNAL_EXIT" if tgt == 0 else "SIGNAL")
            p = pos[s]
            if uses_stops and p.shares != 0 and p.stop is None and i > 0:
                a0 = blk[s]["vol"]["atr"][i - 1]
                if a0 is not None:
                    p.stop = (
                        b.open - cfg.stop_atr * a0 if p.shares > 0 else b.open + cfg.stop_atr * a0
                    )
            if p.shares != 0 and p.stop is not None:
                hit_gap = (b.open <= p.stop) if p.shares > 0 else (b.open >= p.stop)
                hit = (b.low <= p.stop) if p.shares > 0 else (b.high >= p.stop)
                if hit_gap or hit:
                    px = b.open if hit_gap else p.stop
                    blocked[s] = 1 if p.shares > 0 else -1
                    out.stop_exits += 1
                    out.gap_stop_exits += 1 if hit_gap else 0
                    fill(s, d, i, -p.shares, px, b.volume, "STOP_GAP" if hit_gap else "STOP")
        # 3) close: borrow, mark, decide
        equity = cash
        gross = net = 0.0
        closes: dict[str, float] = {}
        for s in syms:
            p = pos[s]
            i = idx[s].get(d)
            if i is not None:
                last_close[s], last_i[s] = series[s].bars[i].close, i
            if s not in last_close:
                continue
            c = last_close[s]
            closes[s] = c
            if p.shares != 0:
                val = p.shares * c
                equity += val
                gross += abs(val)
                net += val
                if p.shares < 0 and i is not None:
                    borrow = abs(val) * cfg.short_borrow_bps / 1e4 / 252
                    cash -= borrow
                    equity -= borrow
                    p.trade_cash -= borrow
                    out.borrow_paid += borrow
        out.days.append(d)
        out.equity.append(equity)
        out.gross.append(gross / equity if equity > 0 else 0.0)
        out.net.append(net / equity if equity > 0 else 0.0)
        if equity <= 0:
            out.flags.append(f"EQUITY_EXHAUSTED:{d.isoformat()}")
            break
        targets: dict[str, float | None] = {}
        regimes: dict[str, str | None] = {}
        for s in syms:
            i = idx[s].get(d)
            if i is None:
                continue
            if mode == "buy_hold":
                if s not in bought:
                    targets[s] = 1.0 / n_sym
                    bought.add(s)
                continue
            if mode == "sma_cross":
                f_, s_ = sma_f[s][i], sma_s[s][i]
                targets[s] = (1.0 / n_sym) if f_ is not None and s_ is not None and f_ > s_ else 0.0
                continue
            comp = sig[s][i]
            rg = blk[s]["regime"]["regime"][i]
            regimes[s] = rg
            vb = blk[s]["vol"]
            sr = size(
                equity,
                series[s].bars[i].close,
                vb["atr"][i],
                vb["sizing_vol"][i],
                comp,
                rg,
                adv_dollars(series[s].closes, series[s].volumes, cfg.adv_window, i),
                cfg,
            )
            w = sr.weight
            if s in blocked:
                if w * blocked[s] > 0:
                    w = 0.0
                else:
                    blocked.pop(s)
            targets[s] = w
        tg = sum(abs(w) for w in targets.values() if w is not None)
        tn = sum(w for w in targets.values() if w is not None)
        k = 1.0
        if tg > cfg.max_gross:
            k = min(k, cfg.max_gross / tg)
        if abs(tn) > cfg.max_net:
            k = min(k, cfg.max_net / abs(tn))
        for s, w0 in targets.items():
            if w0 is None:
                continue
            w = w0
            i = idx[s][d]
            c = series[s].bars[i].close
            want = w * k * equity / c
            have = pos[s].shares
            if mode == "buy_hold":
                pending[s] = want
                continue
            if want == 0 and have != 0:
                pending[s] = 0.0
            elif want != 0 and (
                have == 0 or want * have < 0 or abs(want - have) > cfg.rebalance_band * abs(want)
            ):
                pending[s] = want
            if uses_stops:
                a = blk[s]["vol"]["atr"][i]
                p = pos[s]
                if p.shares != 0 and a is not None:
                    trail = c - cfg.stop_atr * a if p.shares > 0 else c + cfg.stop_atr * a
                    if p.stop is None:
                        p.stop = trail
                    else:
                        p.stop = max(p.stop, trail) if p.shares > 0 else min(p.stop, trail)
    # end: mark open trades
    if out.days:
        last = out.days[-1]
        for s in syms:
            p = pos[s]
            if p.shares != 0 and p.entry_day is not None:
                c = last_close.get(s, 0.0)
                out.trades.append(
                    TradeRecord(
                        0,
                        s,
                        p.entry_day.isoformat(),
                        last.isoformat(),
                        p.shares,
                        p.trade_cash + p.shares * c,
                        last_i.get(s, p.entry_index) - p.entry_index,
                        "END",
                    )
                )
    out.metrics = compute(
        out.equity, out.trades, exposures=out.gross, traded_notional=out.traded_notional
    )
    out.flags.append("SURVIVORSHIP_BIAS_PRESENT: today's observation pool, no delisted names")
    out.flags.append("SIMULATED: costs, slippage and impact are model assumptions")
    return out
