"""Point-in-time back-test engine (Phase 7, `engine-v1.1`). Simulation only - no orders are sent.

Daily loop over exchange sessions (pqp.calendar), long-only, equal weight:

1. corporate actions with ex-date = today that were KNOWN by today's open (data.select_actions:
   known_at <= open, latest version known by then; without known_at only if
   `allow_incomplete_actions`, counted): splits scale shares, lot costs AND pending (not yet
   filled) orders of that instrument - buy orders keep whole shares, the fraction is recorded on
   the order and counted, never silently dropped; cash dividends are credited (raw prices +
   actions = total return without adjusted-price leakage). A refused action is counted and warned;
2. delistings today: open positions are closed at the delisting price (BANKRUPTCY without a
   price -> 0; otherwise the last close, flagged DELISTING_PRICE_ASSUMED); delisted names stay
   in the sample up to that day;
3. pending orders fill at today's open (NEXT_OPEN, default) or close (NEXT_CLOSE) through the
   cost model; halted / missing / invalid bars -> the order is skipped and counted;
4. mark to market at the close (no valid close -> last valid close, counted as STALE_MARK);
5. on decision sessions, at the session close: eligible = universe members (membership history)
   that are listed today, have a valid bar today and pass every rule using only signals visible
   at the close (Dataset.query: known_at <= t, latest vintage known by t). Top `max_positions`
   by `rank_by`, equal-weighted; orders execute next session (or at the same close with
   SAME_CLOSE, flagged UNREALISTIC_FILL).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from math import floor
from types import MappingProxyType

from pqp.backtest.costs import CostModel, simulate_fill
from pqp.backtest.data import (
    BENCHMARK_GRACE,
    Bar,
    CorporateAction,
    Dataset,
    benchmark_levels,
    select_actions,
    survivorship_assessment,
)
from pqp.backtest.metrics import Metrics, TradeRecord, compute
from pqp.backtest.strategy import StrategySpec
from pqp.backtest.types import NO_TRADING, Fill, Status, Trust, finite
from pqp.calendar import get_calendar

VERSION = "engine-v1.1"
_GRACE = BENCHMARK_GRACE  # an index close is published shortly after the session close
CASH_BUFFER = 0.005  # equal-weight targets leave 0.5% of equity for simulated trading costs


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    start: date
    end: date
    initial_cash: float = 1_000_000.0
    fill: Fill = Fill.NEXT_OPEN
    risk_free: float = 0.0
    trials: int = 1  # configurations tried before this run (multiple-testing correction)
    allow_incomplete_actions: bool = False  # corporate actions without known_at (flagged)
    allow_incomplete_benchmark: bool = False  # benchmark points without known_at (flagged)


@dataclass(frozen=True, slots=True)
class OrderEvent:
    session: str
    instrument_id: int
    side: str
    requested: float
    filled: float
    price: float | None
    cost: float
    note: str


@dataclass(frozen=True, slots=True)
class BacktestResult:
    status: Status
    sessions: tuple[date, ...]
    equity: tuple[float, ...]
    exposures: tuple[float, ...]
    trades: tuple[TradeRecord, ...]
    orders: tuple[OrderEvent, ...]
    metrics: Metrics | None
    benchmark_levels: tuple[float, ...] | None
    pit: Mapping[str, int]
    survivorship: Mapping[str, object]
    flags: Mapping[str, int]
    warnings: tuple[str, ...]
    unverified_inputs_used: bool
    spec_fingerprint: str
    data_fingerprint: str
    total_costs: float
    version: str = VERSION
    note: str = NO_TRADING
    benchmark_status: str = "NOT_SUPPLIED"  # PIT_COMPLETE / PIT_INCOMPLETE / UNAVAILABLE:<why>


@dataclass
class _Lot:
    shares: float
    cost_per_share: float
    entry_index: int
    entry_date: date


@dataclass
class _Order:
    instrument_id: int
    delta: float  # signed shares (+ buy / - sell), in the shares of the current split basis
    split_factor: float = 1.0  # product of the splits applied while pending
    unfilled_fraction: float = 0.0  # buy shares lost to whole-share rounding after a split

    def note(self) -> str:
        if self.split_factor == 1.0:
            return ""
        out = f"SPLIT_ADJUSTED x{self.split_factor:g}"
        if self.unfilled_fraction > 1e-9:
            out += f"; {self.unfilled_fraction:.6g} share fraction not ordered (whole shares)"
        return out


@dataclass
class _State:
    cash: float
    positions: dict[int, float] = field(default_factory=dict)
    lots: dict[int, list[_Lot]] = field(default_factory=dict)
    dividends: dict[int, float] = field(default_factory=dict)
    last_close: dict[int, float] = field(default_factory=dict)


def _fail(spec: StrategySpec, data: Dataset, why: str) -> BacktestResult:
    return BacktestResult(Status.INVALID_INPUT, (), (), (), (), (), None, None,
                          MappingProxyType({}), MappingProxyType({}), MappingProxyType({}),
                          (why,), False, spec.fingerprint(), data.fingerprint(), 0.0)  # fmt: skip


def run_backtest(spec: StrategySpec, data: Dataset, costs: CostModel,
                 cfg: BacktestConfig) -> BacktestResult:  # fmt: skip
    if cfg.start > cfg.end:
        return _fail(spec, data, "start after end")
    if not finite(cfg.initial_cash) or cfg.initial_cash <= 0 or not finite(cfg.risk_free):
        return _fail(spec, data, "initial cash / risk-free rate invalid")
    if not all(isinstance(x, bool) for x in (cfg.allow_incomplete_actions,
                                             cfg.allow_incomplete_benchmark)):  # fmt: skip
        return _fail(spec, data, "PIT policy flags must be bool")
    try:  # R7-03: a plain string ("NEXT_OPEN" from JSON) must not take the wrong branch
        cfg = replace(cfg, fill=Fill(cfg.fill))
    except ValueError:
        return _fail(spec, data, f"unknown fill assumption {cfg.fill!r}")
    if not isinstance(cfg.trials, int) or isinstance(cfg.trials, bool) or cfg.trials < 1:
        return _fail(spec, data, "trials must be an int >= 1")  # R7-08
    cal = get_calendar(data.calendar_code)
    sessions = cal.sessions(cfg.start, cfg.end)
    days = [s.session_date for s in sessions]
    flags: Counter[str] = Counter()
    pit: Counter[str] = Counter()
    warnings: list[str] = []
    session_set = set(days)
    off = sum(1 for b in data.bars if cfg.start <= b.session <= cfg.end
              and b.session not in session_set)  # fmt: skip
    if off:
        flags["NON_SESSION_BAR_IGNORED"] += off
    if cfg.fill is Fill.SAME_CLOSE:
        warnings.append("UNREALISTIC_FILL: orders fill at the same close used for the decision")
    st = _State(cfg.initial_cash)
    equity: list[float] = []
    exposures: list[float] = []
    trades: list[TradeRecord] = []
    orders: list[OrderEvent] = []
    pending: list[_Order] = []  # decided at a close, filled at the next session
    actions_by_day: dict[date, list[CorporateAction]] = defaultdict(list)
    for a in data.actions:
        if cfg.start <= a.ex_date <= cfg.end:
            if a.ex_date in session_set:
                actions_by_day[a.ex_date].append(a)
            else:
                flags["CORPORATE_ACTION_OFF_SESSION_IGNORED"] += 1
    actions_refused_on_book = 0
    for k in ("actions_used_known", "actions_used_pit_incomplete",
              "actions_refused_known_after_open", "actions_refused_known_at_missing",
              "actions_refused_ambiguous", "actions_superseded_versions",
              "signals_refused_ambiguous", "actions_known_at_upper_bound"):  # fmt: skip
        pit[k] = 0  # always reported, also when no action occurs (data completeness record)
    notional = 0.0
    total_cost = 0.0
    unverified_used = False

    def valid_bar(inst: int, d: date) -> Bar | None:
        b = data.bar(inst, d)
        if b is None:
            return None
        why = b.problem()
        if why is not None:
            flags[f"INVALID_BAR:{why}"] += 1
            return None
        return b

    def close_lots(inst: int, q: float, net_price: float, i: int, d: date, reason: str) -> None:
        lots = st.lots.get(inst, [])
        remaining, basis, first_entry, first_idx = q, 0.0, None, None
        while remaining > 1e-9 and lots:
            lot = lots[0]
            take = min(lot.shares, remaining)
            basis += take * lot.cost_per_share
            if first_entry is None:
                first_entry, first_idx = lot.entry_date, lot.entry_index
            lot.shares -= take
            remaining -= take
            if lot.shares <= 1e-9:
                lots.pop(0)
        pnl = q * net_price - basis
        if st.positions.get(inst, 0.0) <= 1e-9:
            pnl += st.dividends.pop(inst, 0.0)
        sym = data.instrument(inst).symbol_on(d)
        held = i - (first_idx if first_idx is not None else i)
        entry = (first_entry or d).isoformat()
        trades.append(TradeRecord(inst, sym, entry, d.isoformat(), q, pnl, held, reason))

    def execute(inst: int, delta: float, price_field: str, i: int, d: date,
                note: str = "") -> None:  # fmt: skip
        nonlocal notional, total_cost
        side = 1 if delta > 0 else -1
        b = data.bar(inst, d)
        if b is None or b.halted or b.problem() is not None:
            why = "HALTED" if b is not None and b.halted else "NO_VALID_BAR"
            flags[f"ORDER_SKIPPED_{why}"] += 1
            orders.append(OrderEvent(d.isoformat(), inst, "BUY" if side > 0 else "SELL",
                                     abs(delta), 0.0, None, 0.0,
                                     f"{why}; {note}" if note else why))  # fmt: skip
            return
        ref = getattr(b, price_field)
        q = abs(delta) if side < 0 else float(floor(abs(delta)))
        if side < 0:
            q = min(q, st.positions.get(inst, 0.0))
        if q <= 0:
            return
        f = simulate_fill(costs, side, q, ref, b.volume)
        if side > 0 and f.shares > 0 and f.shares * f.price + f.commission > st.cash:
            unit = f.price * (1 + costs.commission_bps / 1e4)
            affordable = float(floor(st.cash / unit * 0.999))
            flags["BUY_REDUCED_BY_CASH"] += 1
            if affordable > 0:
                f = simulate_fill(costs, side, affordable, ref, b.volume)
            if affordable <= 0 or f.shares * f.price + f.commission > st.cash:
                orders.append(OrderEvent(d.isoformat(), inst, "BUY", q, 0.0, None, 0.0,
                                         f"INSUFFICIENT_CASH; {note}" if note else
                                         "INSUFFICIENT_CASH"))  # fmt: skip
                return
        if f.liquidity_limited:
            flags["LIQUIDITY_LIMITED_FILL"] += 1
        if f.volume_unknown:
            flags["VOLUME_UNKNOWN_NO_LIQUIDITY_CHECK"] += 1
        if f.shares <= 0:
            orders.append(OrderEvent(d.isoformat(), inst, "BUY" if side > 0 else "SELL", q, 0.0,
                                     None, 0.0, f"NO_LIQUIDITY; {note}" if note else
                                     "NO_LIQUIDITY"))  # fmt: skip
            return
        notional += f.shares * f.price
        total_cost += f.cost
        if side > 0:
            st.cash -= f.shares * f.price + f.commission
            st.positions[inst] = st.positions.get(inst, 0.0) + f.shares
            st.lots.setdefault(inst, []).append(
                _Lot(f.shares, (f.shares * f.price + f.commission) / f.shares, i, d)
            )
        else:
            st.cash += f.shares * f.price - f.commission
            st.positions[inst] = st.positions.get(inst, 0.0) - f.shares
            if st.positions[inst] <= 1e-9:
                st.positions.pop(inst)
            close_lots(inst, f.shares, f.price - f.commission / f.shares, i, d, "SIGNAL")
        orders.append(OrderEvent(d.isoformat(), inst, "BUY" if side > 0 else "SELL", q, f.shares,
                                 f.price, f.cost, note))  # fmt: skip

    price_field = "open" if cfg.fill is Fill.NEXT_OPEN else "close"
    for i, s in enumerate(sessions):
        d = s.session_date
        # 1. corporate actions known by today's open (PIT)
        sel = select_actions(actions_by_day.get(d, ()), s.regular_open,
                             cfg.allow_incomplete_actions)  # fmt: skip
        pit["actions_refused_known_after_open"] += len(sel.refused_future)
        pit["actions_refused_known_at_missing"] += len(sel.refused_incomplete)
        pit["actions_refused_ambiguous"] += len(sel.refused_ambiguous)  # RR-07
        pit["actions_superseded_versions"] += sel.superseded
        book = set(st.positions) | {o.instrument_id for o in pending}
        actions_refused_on_book += sum(
            1 for a in sel.refused_future + sel.refused_incomplete + sel.refused_ambiguous
            if a.instrument_id in book)  # fmt: skip
        for a, proof in sel.applied:
            inst = a.instrument_id
            pit["actions_used_known" if proof == "KNOWN" else "actions_used_pit_incomplete"] += 1
            if a.known_at_basis == "EX_DATE_OPEN_UPPER_BOUND":
                pit["actions_known_at_upper_bound"] += 1
            if a.kind == "SPLIT":
                if inst in st.positions:
                    st.positions[inst] *= a.value
                    for lot in st.lots.get(inst, []):
                        lot.shares *= a.value
                        lot.cost_per_share /= a.value
                    flags["SPLIT_APPLIED"] += 1
                if inst in st.last_close:
                    st.last_close[inst] /= a.value
                for o in pending:  # not yet filled: same economic exposure in post-split shares
                    if o.instrument_id != inst:
                        continue
                    o.split_factor *= a.value
                    scaled = o.delta * a.value
                    if scaled > 0:  # buys are whole shares; the fraction is recorded, not hidden
                        whole = float(floor(scaled + 1e-9))
                        if scaled - whole > 1e-9:
                            o.unfilled_fraction = o.unfilled_fraction * a.value + scaled - whole
                            flags["SPLIT_ORDER_FRACTION_NOT_ORDERED"] += 1
                        scaled = whole
                    o.delta = scaled
                    flags["SPLIT_PENDING_ORDER_ADJUSTED"] += 1
            elif inst in st.positions:
                amount = st.positions[inst] * a.value
                st.cash += amount
                st.dividends[inst] = st.dividends.get(inst, 0.0) + amount
                flags["DIVIDEND_CREDITED"] += 1
        # 2. delistings
        for inst in list(st.positions):
            ins = data.instrument(inst)
            # R7-02: closed on the first session ON OR AFTER the delisting date (a vendor date
            # on a weekend / holiday must not leave the position open forever)
            if ins.delisted_on is None or ins.delisted_on > d:
                continue
            if ins.delisted_on != d:
                flags["DELISTED_ON_NON_SESSION_DATE"] += 1
            q = st.positions.pop(inst)
            if ins.delisting_price is not None:
                px = ins.delisting_price
            elif ins.delist_reason == "BANKRUPTCY":
                px = 0.0
                flags["DELISTING_PRICE_ASSUMED_ZERO"] += 1
            else:
                px = st.last_close.get(inst, 0.0)
                flags["DELISTING_PRICE_ASSUMED_LAST_CLOSE"] += 1
            st.cash += q * px
            st.last_close.pop(inst, None)
            close_lots(inst, q, px, i, d, "DELISTED")
            pending = [o for o in pending if o.instrument_id != inst]
        # R7-01: an order decided while the name was listed is cancelled once it no longer is
        dead = [o for o in pending if not data.instrument(o.instrument_id).listed(d)]
        for o in dead:
            flags["ORDER_CANCELLED_NOT_LISTED"] += 1
            orders.append(OrderEvent(d.isoformat(), o.instrument_id,
                                     "BUY" if o.delta > 0 else "SELL", abs(o.delta), 0.0, None,
                                     0.0, "CANCELLED_NOT_LISTED"))  # fmt: skip
        pending = [o for o in pending if data.instrument(o.instrument_id).listed(d)]
        # 3. pending orders (sells first)
        if pending and cfg.fill is not Fill.SAME_CLOSE:
            for o in sorted(pending, key=lambda x: x.delta):
                if o.delta != 0:
                    execute(o.instrument_id, o.delta, price_field, i, d, o.note())
                else:
                    orders.append(OrderEvent(d.isoformat(), o.instrument_id, "BUY", 0.0, 0.0,
                                             None, 0.0, o.note()))  # fmt: skip
            pending = []
        # 4. mark to market
        held_value = 0.0
        for inst, q in st.positions.items():
            b = valid_bar(inst, d)
            if b is not None:
                st.last_close[inst] = b.close
            else:
                flags["STALE_MARK"] += 1
            held_value += q * st.last_close.get(inst, 0.0)
        eq = st.cash + held_value
        # 5. decision at the close
        last = i == len(sessions) - 1
        if i % spec.rebalance_every == 0 and (cfg.fill is Fill.SAME_CLOSE or not last):
            t: datetime = s.regular_close
            pit["decisions"] += 1
            scored: list[tuple[float, int]] = []
            for inst in sorted(data.universe.active(d)):
                if not data.instrument(inst).listed(d) or valid_bar(inst, d) is None:
                    continue
                q_ = data.query(inst, spec.signals(), t, allow_incomplete=spec.allow_incomplete_pit,
                                allow_unverified=spec.allow_unverified)  # fmt: skip
                pit["future_rejected"] += q_.future_rejected
                pit["incomplete_rejected"] += q_.incomplete_rejected
                pit["unverified_ignored"] += q_.unverified_ignored
                pit["signals_refused_ambiguous"] += q_.ambiguous_rejected
                if any(n not in q_.values for n in spec.signals()):
                    pit["missing_signal"] += 1
                    continue
                for v in q_.values.values():
                    pit["reads_known" if v.proof == "KNOWN" else "reads_published_only"] += 1
                    if v.point.trust is Trust.UNVERIFIED:
                        unverified_used = True
                if all(r.passes(q_.values[r.signal].point.value) for r in spec.rules):
                    rank = q_.values[spec.rank_by].point.value if spec.rank_by else 0.0
                    scored.append((rank, inst))
            chosen = [inst for _, inst in sorted(scored, key=lambda x: (-x[0], x[1]))
                      [: spec.max_positions]]  # fmt: skip
            targets: dict[int, float] = {}
            for inst in chosen:
                # today's close (valid: eligibility requires it); last_close of a name held earlier
                # can be stale - and pre-split - so it is not used for sizing (T-17)
                px = data.bar(inst, d).close  # type: ignore[union-attr]
                budget = eq * (1 - CASH_BUFFER) / len(chosen)
                targets[inst] = floor(budget / px) if px > 0 else 0.0
            new_orders = [(inst, -q) for inst, q in st.positions.items() if inst not in targets]
            new_orders += [(inst, tq - st.positions.get(inst, 0.0)) for inst, tq in targets.items()
                           if abs(tq - st.positions.get(inst, 0.0)) >= 1]  # fmt: skip
            if cfg.fill is Fill.SAME_CLOSE:
                for inst, delta in sorted(new_orders, key=lambda x: x[1]):
                    execute(inst, delta, "close", i, d)
                held_value = sum(q * st.last_close.get(k, 0.0) for k, q in st.positions.items())
                eq = st.cash + held_value
            else:
                pending = [_Order(inst, delta) for inst, delta in new_orders]
        equity.append(eq)
        exposures.append(held_value / eq if eq > 0 else 0.0)
    if st.positions:
        warnings.append(f"OPEN_POSITIONS_AT_END: {len(st.positions)} (marked, not counted as "
                        "closed trades)")  # fmt: skip
    if unverified_used:
        warnings.append("UNVERIFIED_INPUTS: results depend on unverified signals (e.g. Phase 6 "
                        "valuation pending independent review)")  # fmt: skip
    if pit["reads_published_only"]:
        warnings.append("PIT_INCOMPLETE: some signals were proven only by published_at")
    if pit["actions_used_pit_incomplete"]:
        warnings.append(f"PIT_INCOMPLETE_ACTIONS: {pit['actions_used_pit_incomplete']} corporate "
                        "action(s) without known_at were applied (explicitly allowed)")  # fmt: skip
    if pit["actions_known_at_upper_bound"]:
        n_ub = pit["actions_known_at_upper_bound"]
        warnings.append(f"CORPORATE_ACTION_TIME_UPPER_BOUND: {n_ub} "
                        "action(s) carry no announcement time; the ex-date open was used as the "
                        "latest possible knowledge time (conservative, lower time "
                        "confidence)")  # fmt: skip
    if actions_refused_on_book:
        warnings.append(f"CORPORATE_ACTION_NOT_APPLIED: {actions_refused_on_book} action(s) on "
                        "held / pending names were not known by the ex-date open (known_at "
                        "missing or later); raw prices are not adjusted for them, so P&L around "
                        "those dates is unreliable")  # fmt: skip
    bs = benchmark_levels(data.benchmark,
                          [(x.session_date, x.regular_close) for x in sessions],
                          cfg.allow_incomplete_benchmark)  # fmt: skip
    flags.update(bs.flags)
    bench = None if bs.levels is None else list(bs.levels)
    if bs.status.startswith("UNAVAILABLE"):
        warnings.append(f"BENCHMARK_{bs.status}: benchmark-relative return and regime breakdown "
                        "are not computed")  # fmt: skip
    elif bs.status == "PIT_INCOMPLETE":
        warnings.append("PIT_INCOMPLETE_BENCHMARK: benchmark points without known_at were used "
                        "(explicitly allowed)")  # fmt: skip
    if pit["signals_refused_ambiguous"]:
        warnings.append(f"SIGNAL_AMBIGUOUS: {pit['signals_refused_ambiguous']} signal read(s) "
                        "refused - conflicting values known at the same time")  # fmt: skip
    status = Status.OK if len(equity) >= 2 else Status.INSUFFICIENT_DATA
    if status is Status.OK and (actions_refused_on_book or pit["signals_refused_ambiguous"]):
        status = Status.PARTIAL  # RR-10: unreliable P&L / refused inputs are never plain OK
    metrics = compute(equity, trades, exposures, notional, bench, cfg.risk_free, cfg.trials) if (
        equity) else None  # fmt: skip
    surv = survivorship_assessment(data, cfg.start, cfg.end)
    warnings.extend(str(f) for f in surv["flags"])  # type: ignore[attr-defined]
    return BacktestResult(status, tuple(days), tuple(equity), tuple(exposures), tuple(trades),
                          tuple(orders), metrics, None if bench is None else tuple(bench),
                          MappingProxyType(dict(pit)), MappingProxyType(surv),
                          MappingProxyType(dict(flags)), tuple(warnings), unverified_used,
                          spec.fingerprint(), data.fingerprint(), total_cost,
                          benchmark_status=bs.status)  # fmt: skip
