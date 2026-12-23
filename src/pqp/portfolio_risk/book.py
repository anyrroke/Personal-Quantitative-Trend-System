"""Module 1 - portfolio data (`book-v1`).

A portfolio is supplied by the user (manual entry or file import); no broker account is read and
nothing is ever sent to one. Kinds are kept apart:

    ACTUAL   the user's real holdings, entered by the user (never filled from a watch list)
    MANUAL   a hand-built research portfolio
    PAPER    simulated trading
    MODEL    a model / target allocation
    WHAT_IF  a throw-away copy for simulation; it can never be saved over another kind

Valuation (base currency B, FX rate x_c = value of 1 unit of currency c in B):
    market value_i = quantity_i x price_i x multiplier_i x x_c       (signed: shorts negative)
    NAV            = sum_i market value_i + sum_c cash_c x x_c
    weight_i       = market value_i / NAV ; gross = sum |mv_i| / NAV ; net = sum mv_i / NAV
A position without a usable price or FX rate is NOT valued at 0: it is listed and the NAV status
becomes INSUFFICIENT_DATA (weights are then computed on the valued part only and flagged).

Transactions are replayed with the AVERAGE-COST method:
    buy  q at p, fee f:  cost += q p m + f ; qty += q
    sell q at p, fee f:  realised += q (p m - avg) - f ; cost -= q avg ; qty -= q
(avg = cost / qty per unit incl. multiplier). Short positions mirror this. Cash moves with every
trade, fee, deposit, withdrawal and dividend. The NAV curve is the daily replay of positions and
cash at each day's close; its return excludes external cash flows (deposits / withdrawals):
    r_t = (NAV_t - flow_t) / NAV_{t-1} - 1
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pqp.portfolio_risk.common import (
    INSUFFICIENT_DATA,
    INVALID_PRICE,
    MISSING_DATA,
    OK,
    PARTIAL,
    UNSUPPORTED_ASSET,
    RiskError,
    fingerprint,
    finite,
)

VERSION = "book-v1"


class Kind(StrEnum):
    ACTUAL = "ACTUAL"
    MANUAL = "MANUAL"
    PAPER = "PAPER"
    MODEL = "MODEL"
    WHAT_IF = "WHAT_IF"


class AssetType(StrEnum):
    STOCK = "STOCK"
    ETF = "ETF"
    OPTION = "OPTION"


@dataclass(frozen=True)
class OptionSpec:
    underlying: str
    right: str  # "C" | "P"
    strike: float
    expiry: date
    multiplier: float  # the contract's real multiplier (no default is assumed)

    def __post_init__(self) -> None:
        if self.right not in ("C", "P"):
            raise RiskError("option right must be C or P")
        if not (finite(self.strike) and self.strike > 0):
            raise RiskError("option strike must be positive")
        if not (finite(self.multiplier) and self.multiplier > 0):
            raise RiskError("option multiplier must be positive (use the contract's own)")

    @property
    def code(self) -> str:
        return f"{self.underlying} {self.expiry.isoformat()} {self.right}{self.strike:g}"


@dataclass(frozen=True)
class Position:
    symbol: str  # stock / ETF ticker, or the option code
    asset_type: AssetType
    quantity: float  # shares or contracts; negative = short / written
    currency: str = "USD"
    cost_basis: float | None = None  # total cost in the position currency (positive)
    option: OptionSpec | None = None

    def __post_init__(self) -> None:
        if not finite(self.quantity) or self.quantity == 0:
            raise RiskError(f"{self.symbol}: quantity must be a non-zero number")
        if (self.asset_type is AssetType.OPTION) != (self.option is not None):
            raise RiskError(f"{self.symbol}: an OPTION needs an option spec, other assets none")

    @property
    def multiplier(self) -> float:
        return self.option.multiplier if self.option else 1.0

    @property
    def underlying(self) -> str:
        return self.option.underlying if self.option else self.symbol


@dataclass(frozen=True)
class Transaction:
    day: date
    action: str  # BUY | SELL | DEPOSIT | WITHDRAW | DIVIDEND | FEE
    symbol: str | None = None
    quantity: float = 0.0
    price: float = 0.0
    fee: float = 0.0
    currency: str = "USD"
    asset_type: AssetType = AssetType.STOCK
    option: OptionSpec | None = None
    amount: float = 0.0  # DEPOSIT / WITHDRAW / DIVIDEND / FEE cash amount (positive)

    def __post_init__(self) -> None:
        if self.action not in ("BUY", "SELL", "DEPOSIT", "WITHDRAW", "DIVIDEND", "FEE"):
            raise RiskError(f"unknown transaction action {self.action}")
        if self.action in ("BUY", "SELL"):
            if not self.symbol or not (finite(self.quantity) and self.quantity > 0):
                raise RiskError("BUY / SELL need a symbol and a positive quantity")
            if not (finite(self.price) and self.price >= 0) or not finite(self.fee):
                raise RiskError("BUY / SELL need a finite price and fee")
        elif not (finite(self.amount) and self.amount >= 0):
            raise RiskError(f"{self.action} needs a non-negative amount")


@dataclass(frozen=True)
class Portfolio:
    id: str
    name: str
    kind: Kind
    base_currency: str = "USD"
    positions: tuple[Position, ...] = ()
    cash: Mapping[str, float] = field(default_factory=dict)
    transactions: tuple[Transaction, ...] = ()
    allow_short: bool = False
    created_at: datetime | None = None
    source: str = "USER_ENTERED"

    def __post_init__(self) -> None:
        if not self.allow_short:
            short = [p.symbol for p in self.positions if p.quantity < 0]
            if short:
                raise RiskError(f"short positions not allowed in this portfolio: {short}")
        syms = [p.symbol for p in self.positions]
        if len(syms) != len(set(syms)):
            raise RiskError("duplicate positions")
        for c, v in self.cash.items():
            if not finite(v):
                raise RiskError(f"cash {c} must be a finite number")

    @property
    def version(self) -> str:
        return fingerprint(self.kind, self.base_currency, self.positions, dict(self.cash),
                           self.transactions, self.allow_short)  # fmt: skip

    def as_what_if(self, suffix: str = "what-if") -> Portfolio:
        return replace(self, id=f"{self.id}:{suffix}", name=f"{self.name} ({suffix})",
                       kind=Kind.WHAT_IF, source=f"COPY_OF:{self.id}")  # fmt: skip


@dataclass(frozen=True)
class Valued:
    symbol: str
    asset_type: str
    underlying: str
    quantity: float
    price: float | None
    currency: str
    fx: float | None
    market_value: float | None  # base currency, signed
    weight: float | None
    unrealized_pnl: float | None
    status: str
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Valuation:
    portfolio_id: str
    kind: str
    base_currency: str
    nav: float | None
    cash: float | None
    cash_weight: float | None
    gross: float | None
    net: float | None
    positions: tuple[Valued, ...]
    status: str
    flags: tuple[str, ...]
    unvalued: tuple[str, ...]
    version: str = VERSION

    def weights(self) -> dict[str, float]:
        return {p.symbol: p.weight for p in self.positions if p.weight is not None}


def value(pf: Portfolio, prices: Mapping[str, float], fx: Mapping[str, float]) -> Valuation:
    """Value a portfolio at the given prices (per unit; options per contract unit, i.e. the
    quoted option price) and FX rates into the base currency. Missing prices / FX are listed."""
    rates = {pf.base_currency: 1.0, **{k: v for k, v in fx.items() if finite(v) and v > 0}}
    rows: list[tuple[Position, float | None, float | None, float | None, list[str]]] = []
    unvalued: list[str] = []
    flags: set[str] = set()
    for p in pf.positions:
        fl: list[str] = []
        px = prices.get(p.symbol)
        if px is None:
            fl.append(MISSING_DATA)
        elif not (finite(px) and px >= 0):
            fl.append(INVALID_PRICE)
            px = None
        rate = rates.get(p.currency)
        if rate is None:
            fl.append(f"FX_MISSING:{p.currency}")
        mv = p.quantity * px * p.multiplier * rate if px is not None and rate else None
        if mv is None:
            unvalued.append(p.symbol)
        flags.update(f.split(":")[0] if f.startswith("FX_") else f for f in fl)
        rows.append((p, px, rate, mv, fl))
    cash_total = 0.0
    cash_ok = True
    for c, amount in pf.cash.items():
        rate = rates.get(c)
        if rate is None:
            cash_ok = False
            flags.add("FX_MISSING")
            unvalued.append(f"CASH:{c}")
            continue
        cash_total += amount * rate
    valued_mv = [mv for *_, mv, _ in rows if mv is not None]
    nav = sum(valued_mv) + cash_total
    status = OK if not unvalued else (PARTIAL if valued_mv or cash_total else INSUFFICIENT_DATA)
    if not math.isfinite(nav) or nav <= 0:
        status, nav_v = INSUFFICIENT_DATA, None
    else:
        nav_v = nav
    out = []
    for p, px, rate, mv, fl in rows:
        unreal = None
        if mv is not None and p.cost_basis is not None and rate:
            unreal = mv - math.copysign(p.cost_basis, p.quantity) * rate
        out.append(Valued(
            p.symbol, p.asset_type.value, p.underlying, p.quantity, px, p.currency, rate, mv,
            mv / nav_v if mv is not None and nav_v else None, unreal,
            OK if mv is not None else INSUFFICIENT_DATA, tuple(fl)))  # fmt: skip
    gross = sum(abs(m) for m in valued_mv) / nav_v if nav_v else None
    net = sum(valued_mv) / nav_v if nav_v else None
    return Valuation(
        pf.id, pf.kind.value, pf.base_currency, nav_v,
        cash_total if cash_ok else None, cash_total / nav_v if nav_v and cash_ok else None,
        gross, net, tuple(out), status, tuple(sorted(flags)), tuple(unvalued))  # fmt: skip


@dataclass
class _Lot:
    qty: float = 0.0
    cost: float = 0.0  # signed total cost of the open quantity (incl. multiplier)
    multiplier: float = 1.0
    currency: str = "USD"
    asset_type: AssetType = AssetType.STOCK
    option: OptionSpec | None = None


@dataclass(frozen=True)
class Replay:
    positions: tuple[Position, ...]
    cash: dict[str, float]
    realized: dict[str, float]  # symbol -> realised P&L in the position currency (after fees)
    fees: float
    flows: dict[date, float]  # external cash flows by day (deposits +, withdrawals -), base ccy
    dividends: float


def replay(transactions: Sequence[Transaction], until: date | None = None,
           allow_short: bool = False) -> Replay:  # fmt: skip
    """Rebuild positions, cash and realised P&L from the trade log (average cost)."""
    lots: dict[str, _Lot] = {}
    cash: dict[str, float] = {}
    realized: dict[str, float] = {}
    flows: dict[date, float] = {}
    fees = dividends = 0.0
    for t in sorted(transactions, key=lambda x: x.day):
        if until is not None and t.day > until:
            break
        cash.setdefault(t.currency, 0.0)
        if t.action == "DEPOSIT":
            cash[t.currency] += t.amount
            flows[t.day] = flows.get(t.day, 0.0) + t.amount
            continue
        if t.action == "WITHDRAW":
            cash[t.currency] -= t.amount
            flows[t.day] = flows.get(t.day, 0.0) - t.amount
            continue
        if t.action == "DIVIDEND":
            cash[t.currency] += t.amount
            dividends += t.amount
            continue
        if t.action == "FEE":
            cash[t.currency] -= t.amount
            fees += t.amount
            continue
        assert t.symbol is not None
        mult = t.option.multiplier if t.option else 1.0
        lot = lots.setdefault(t.symbol, _Lot(multiplier=mult, currency=t.currency,
                                             asset_type=t.asset_type, option=t.option))  # fmt: skip
        sign = 1.0 if t.action == "BUY" else -1.0
        q = sign * t.quantity
        notional = t.quantity * t.price * mult
        cash[t.currency] += -sign * notional - t.fee
        fees += t.fee
        if lot.qty == 0 or (lot.qty > 0) == (q > 0):  # opening / adding
            lot.qty += q
            lot.cost += q * t.price * mult
            realized[t.symbol] = realized.get(t.symbol, 0.0) - t.fee
            continue
        avg = lot.cost / lot.qty  # per unit, signed with the lot
        closing = min(abs(q), abs(lot.qty))
        pnl = closing * (t.price * mult - avg) * (1 if lot.qty > 0 else -1)
        realized[t.symbol] = realized.get(t.symbol, 0.0) + pnl - t.fee
        lot.cost -= math.copysign(closing, lot.qty) * avg
        lot.qty += math.copysign(closing, q)
        rest = abs(q) - closing
        if rest > 1e-12:  # flipped through zero
            if not allow_short:
                raise RiskError(f"{t.symbol}: selling more than held needs allow_short")
            lot.qty = math.copysign(rest, q)
            lot.cost = lot.qty * t.price * mult
    positions = tuple(
        Position(s, lot.asset_type, lot.qty, lot.currency, abs(lot.cost), lot.option)
        for s, lot in sorted(lots.items()) if abs(lot.qty) > 1e-12
    )  # fmt: skip
    if not allow_short and any(p.quantity < 0 for p in positions):
        raise RiskError("short position from the trade log needs allow_short")
    return Replay(positions, cash, realized, fees, flows, dividends)


def nav_curve(transactions: Sequence[Transaction], closes: Mapping[str, Mapping[date, float]],
              days: Sequence[date], base: str = "USD",
              allow_short: bool = False) -> dict[str, Any]:  # fmt: skip
    """Daily NAV of the replayed trade log at each day's close (base-currency assets only; a
    foreign-currency position needs a dated FX series and is reported UNSUPPORTED here)."""
    out: list[dict[str, Any]] = []
    prev: float | None = None
    flags: set[str] = set()
    for d in days:
        r = replay(transactions, d, allow_short)
        if any(c != base for c in r.cash) or any(p.currency != base for p in r.positions):
            flags.add(UNSUPPORTED_ASSET)
            return {"points": [], "status": INSUFFICIENT_DATA, "flags": sorted(flags),
                    "reason": "multi-currency NAV history needs dated FX rates"}  # fmt: skip
        nav = r.cash.get(base, 0.0)
        missing = []
        for p in r.positions:
            px = closes.get(p.symbol, {}).get(d)
            if px is None:
                missing.append(p.symbol)
                continue
            nav += p.quantity * px * p.multiplier
        if missing:
            flags.add(MISSING_DATA)
            out.append({"day": d, "nav": None, "return": None, "missing": missing})
            prev = None
            continue
        flow = r.flows.get(d, 0.0)
        ret = (nav - flow) / prev - 1 if prev else None
        out.append({"day": d, "nav": nav, "return": ret, "flow": flow, "missing": []})
        prev = nav
    status = OK if not flags else PARTIAL
    return {"points": out, "status": status, "flags": sorted(flags),
            "formula": "r_t = (NAV_t - external flow_t) / NAV_{t-1} - 1"}  # fmt: skip


def pnl(pf: Portfolio, valuation: Valuation) -> dict[str, Any]:
    """Realised (from the trade log, if any) and unrealised (market value - cost basis) P&L."""
    realized: dict[str, float] = {}
    fees = 0.0
    if pf.transactions:
        r = replay(pf.transactions, allow_short=pf.allow_short)
        realized, fees = r.realized, r.fees
    unreal = {p.symbol: p.unrealized_pnl for p in valuation.positions}
    known = [v for v in unreal.values() if v is not None]
    return {
        "realized": realized,
        "realized_total": sum(realized.values()) if realized else None,
        "unrealized": unreal,
        "unrealized_total": sum(known) if known else None,
        "unrealized_missing": [s for s, v in unreal.items() if v is None],
        "fees": fees,
        "method": "average cost; unrealised = market value - cost basis (base currency)",
    }
