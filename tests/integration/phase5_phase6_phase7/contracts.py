"""TEST-SIDE contract helpers for the Phase 5/6/7 SYNTHETIC-DATA integration tests.

There is NO production adapter from Phase 5 (pqp.intelligence / pqp.factors) to Phase 7
(pqp.backtest): Phase 7 may not import Phase 5 and nothing in src/ maps the two. The mapping
below is the contract these tests verify against - test code only, never imported by src/. It
follows the Phase 7 PIT rules: a value becomes a SignalPoint only when it exists and is finite
(missing / non-finite -> no point, recorded in `missing`, never 0); known_at = the Phase 5
computation time (as_of, timezone-aware), observation_date = the exchange session it describes,
source / vintage name the producing Phase 5 module and version.

The Phase 6 -> Phase 7 path uses the PRODUCTION adapter pqp.backtest.adapters (UNVERIFIED,
DISABLED by default). Every number here is SYNTHETIC-TEST-DATA; nothing is real market data.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime

from pqp.backtest.data import (
    Bar,
    Benchmark,
    BenchmarkPoint,
    Dataset,
    Instrument,
    Membership,
    SignalPoint,
    Universe,
)
from pqp.backtest.types import MARKET, finite
from pqp.calendar import get_calendar
from pqp.core.enums import AssetType, Interval
from pqp.factors.dual import evaluate
from pqp.factors.types import DualScore, PriceSeries
from pqp.intelligence.regime import RegimeReport, analyse
from pqp.intelligence.risk import RiskScore, market_risk
from tests.unit.factors.synthetic import after_close, instrument_series, make_input
from tests.unit.phase5.market_synthetic import build

SRC = "SYNTHETIC-TEST-DATA"
P5_SOURCE = "phase5-intelligence"
CAL = get_calendar("NYSE")
RISK_OFF_LABELS = frozenset({"RISK_OFF", "TRENDING_DOWN", "HIGH_VOLATILITY"})


def close_of(d: date) -> datetime:
    s = CAL.session(d)
    assert s is not None
    return s.regular_close


@dataclass
class Mapped:
    signals: list[SignalPoint] = field(default_factory=list)
    missing: list[tuple[str, str]] = field(default_factory=list)  # (signal name, reason)

    def add(self, inst: int, name: str, value: float | None, session: date, as_of: datetime,
            vintage: str, why_missing: str = "MISSING") -> None:  # fmt: skip
        if as_of.utcoffset() is None:
            raise ValueError("Phase 5 as_of must be timezone-aware")
        if value is None:
            self.missing.append((name, why_missing))
        elif not finite(value):
            self.missing.append((name, "NON_FINITE"))
        else:
            self.signals.append(SignalPoint(inst, name, float(value), session, as_of, None,
                                            vintage, f"{P5_SOURCE}:{vintage}"))  # fmt: skip


def dual_signals(inst: int, dual: DualScore, session: date, as_of: datetime) -> Mapped:
    m = Mapped()
    m.add(inst, "p5.momentum", dual.momentum.score, session, as_of, "factors-momentum")
    m.add(inst, "p5.entry_safety", dual.entry_safety.score, session, as_of, "factors-safety")
    return m


def market_signals(regime: RegimeReport, risk: RiskScore, session: date) -> Mapped:
    """Market-level (instrument MARKET) signals: risk-off indicator and market risk level."""
    m = Mapped()
    label = None if regime.primary == "UNKNOWN" else float(regime.primary in RISK_OFF_LABELS)
    m.add(MARKET, "p5.regime_risk_off", label, session, regime.as_of, regime.version,
          "REGIME_UNKNOWN")  # fmt: skip
    level = None if risk.level is None else float(int(risk.level))
    m.add(MARKET, "p5.market_risk_level", level, session, risk.as_of, risk.version,
          risk.status)  # fmt: skip
    return m


def bars_from_series(inst: int, series: PriceSeries, start: date, end: date) -> list[Bar]:
    """Phase 5 daily PriceSeries -> Phase 7 raw bars (synthetic series have no corporate
    actions, so the price basis is unaffected; source stays SYNTHETIC)."""
    out = []
    for b in series.bars:
        d = CAL.local_date(b.ts)
        if start <= d <= end:
            out.append(Bar(inst, d, b.open, b.high, b.low, b.close, b.volume, source=SRC))
    return out


@dataclass(frozen=True)
class Chain:
    """A synthetic world shared by Phase 5, 6 and 7 for one end-to-end run."""

    days: tuple[date, ...]  # Phase 7 back-test sessions
    decisions: tuple[date, ...]  # sessions whose PREVIOUS evening produced Phase 5 signals
    dataset: Dataset
    phase5_missing: tuple[tuple[str, str], ...]
    regimes: tuple[tuple[date, str, str], ...]  # (session, primary, market risk level/status)


def build_chain(scenario: str = "BEAR", n_inst: int = 3, sessions: int = 252,
                every: int = 21, extra_signals: Sequence[SignalPoint] = ()) -> Chain:  # fmt: skip
    mk = build(scenario)
    days = tuple(mk.days[-sessions:])
    index = instrument_series(seed=2, asset_type=AssetType.INDEX, symbol="ZZIDX", intraday=False)
    series = {k: instrument_series(drift=0.0010 - 0.0004 * k, seed=10 + k, intraday=False,
                                   symbol=f"ZZE2E{k}") for k in range(1, n_inst + 1)}  # fmt: skip
    signals: list[SignalPoint] = []
    missing: list[tuple[str, str]] = []
    regimes: list[tuple[date, str, str]] = []
    decisions = tuple(days[i] for i in range(0, len(days), every))
    for d in decisions:
        prev = days[days.index(d) - 1] if days.index(d) > 0 else mk.days[mk.days.index(d) - 1]
        as_of = after_close(prev)  # computed the evening before the decision session
        rep = analyse(replace(mk.inp, as_of=as_of))
        risk = market_risk(rep)
        ms = market_signals(rep, risk, prev)
        signals += ms.signals
        missing += ms.missing
        regimes.append((d, rep.primary, risk.level.name if risk.level is not None else risk.status))
        for k, s in series.items():
            dual = evaluate(make_input(s, as_of, market=index))
            m = dual_signals(k, dual, prev, as_of)
            signals += m.signals
            missing += m.missing
    bars = [b for k, s in series.items() for b in bars_from_series(k, s[Interval.D1], days[0],
                                                                    days[-1])]  # fmt: skip
    spx = mk.inp.indices[mk.inp.benchmark]
    bench = Benchmark("ZZ-SYNTHETIC-SPX", SRC, tuple(
        BenchmarkPoint(CAL.local_date(b.ts), b.close, close_of(CAL.local_date(b.ts)))
        for b in spx.bars if days[0] <= CAL.local_date(b.ts) <= days[-1]))  # fmt: skip
    insts = [Instrument(k, ((f"ZZE2E{k}", date(2000, 1, 1), None),), date(2000, 1, 1))
             for k in series]  # fmt: skip
    uni = Universe("ZZ-E2E", tuple(Membership(k, date(2000, 1, 1)) for k in series), True, SRC)
    data = Dataset("NYSE", bars, insts, uni, signals + list(extra_signals), (), bench)
    return Chain(days, decisions, data, tuple(missing), tuple(regimes))
