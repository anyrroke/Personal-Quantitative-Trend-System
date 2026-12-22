"""SYNTHETIC TEST DATA for the Phase 7 back-test tests.

Every price path, corporate action, delisting, membership and signal here is artificial,
deterministic and labelled (source SYNTHETIC-TEST-DATA). It is not real market data, is used
only inside tests and is never written to any database.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from pqp.backtest.costs import ZERO_COST as ZERO_COST
from pqp.backtest.costs import CostModel
from pqp.backtest.data import (
    Bar,
    Benchmark,
    BenchmarkPoint,
    CorporateAction,
    Dataset,
    Instrument,
    Membership,
    SignalPoint,
    Universe,
)
from pqp.backtest.engine import BacktestConfig
from pqp.backtest.strategy import Rule, StrategySpec
from pqp.calendar import get_calendar

SRC = "SYNTHETIC-TEST-DATA"
CAL = get_calendar("NYSE")
START, END = date(2022, 1, 3), date(2024, 12, 31)


def sessions(start: date = START, end: date = END) -> list[date]:
    return [s.session_date for s in CAL.sessions(start, end)]


def close_ts(d: date) -> datetime:
    s = CAL.session(d)
    assert s is not None
    return s.regular_close


def path(n: int, drift: float, vol: float, seed: int, start: float = 100.0) -> list[float]:
    rng = random.Random(seed)
    out, p = [], start
    for _ in range(n):
        p *= 1 + rng.gauss(drift, vol)
        out.append(round(p, 4))
    return out


def bars(inst: int, days: Sequence[date], closes: Sequence[float],
         volume: float | None = 1e6) -> list[Bar]:  # fmt: skip
    out, prev = [], closes[0]
    for d, c in zip(days, closes, strict=True):
        o = prev
        out.append(Bar(inst, d, o, max(o, c) * 1.001, min(o, c) * 0.999, c, volume, source=SRC))
        prev = c
    return out


def trailing_return_signals(
    inst: int, days: Sequence[date], closes: Sequence[float], name: str = "momentum",
    lookback: int = 20,
) -> list[SignalPoint]:  # fmt: skip
    """A momentum-like score known at each session's close (observed that day)."""
    return [SignalPoint(inst, name, closes[i] / closes[i - lookback] - 1, d, close_ts(d), None,
                        "v1", SRC) for i, d in enumerate(days) if i >= lookback]  # fmt: skip


def instrument(inst: int, symbol: str | None = None, **kw: Any) -> Instrument:
    return Instrument(
        inst, ((symbol or f"ZZ{inst:02d}", date(2000, 1, 1), None),), date(2000, 1, 1), **kw
    )


def world(n: int = 6, drifts: Sequence[float] | None = None, seed: int = 1,
          days: Sequence[date] | None = None, benchmark: bool = True,
          point_in_time: bool = True) -> Dataset:  # fmt: skip
    days = list(days or sessions())
    drifts = list(drifts or [0.0008 - 0.0003 * i for i in range(n)])
    all_bars, sigs, insts = [], [], []
    levels = [0.0] * len(days)
    for k in range(n):
        inst = k + 1
        closes = path(len(days), drifts[k], 0.012, seed + inst)
        all_bars += bars(inst, days, closes)
        sigs += trailing_return_signals(inst, days, closes)
        insts.append(instrument(inst))
        levels = [lv + c / closes[0] * 100 / n for lv, c in zip(levels, closes, strict=True)]
    bench = Benchmark(
        "ZZ-EQUAL-WEIGHT",
        SRC,
        tuple(BenchmarkPoint(d, lv, close_ts(d)) for d, lv in zip(days, levels, strict=True)),
    )
    uni = Universe("ZZ-UNIVERSE", tuple(Membership(i.instrument_id, date(2000, 1, 1))
                                        for i in insts), point_in_time, SRC)  # fmt: skip
    return Dataset("NYSE", all_bars, insts, uni, sigs, (), bench if benchmark else None)


def momentum_spec(top: int = 2, threshold: float = -1.0, every: int = 21,
                  **kw: Any) -> StrategySpec:  # fmt: skip
    return StrategySpec(
        "ZZ-MOMENTUM",
        "1.0",
        (Rule("momentum", ">", threshold),),
        "momentum",
        top,
        every,
        params={"top": top, "threshold": threshold},
        **kw,
    )


def cfg(start: date = START, end: date = END, **kw: Any) -> BacktestConfig:
    return BacktestConfig(start, end, **kw)


def single_stock(closes: Sequence[float], days: Sequence[date] | None = None,
                 actions: Sequence[CorporateAction] = (), inst: Instrument | None = None,
                 extra_bars: Sequence[Bar] = (),
                 volume: float | None = 1e6) -> Dataset:  # fmt: skip
    days = list(days or sessions()[: len(closes)])
    ins = inst or instrument(1)
    sig = [SignalPoint(1, "always", 1.0, d, close_ts(d), None, "v1", SRC) for d in days]
    return Dataset("NYSE", bars(1, days, closes, volume) + list(extra_bars), [ins],
                   Universe("ZZ-ONE", (Membership(1, date(2000, 1, 1)),), True, SRC), sig,
                   actions)  # fmt: skip


ALWAYS = StrategySpec("ZZ-ALWAYS", "1.0", (Rule("always", ">=", 1.0),), None, 1, 1)
COSTLY = CostModel("costly", "cost-v1", 10.0, 0.0, 0.0, 25.0, 25.0, 0.5, 0.1)
