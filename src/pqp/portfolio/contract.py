"""Portfolio input contract and point-in-time snapshot (WP8-1).

Holdings are supplied explicitly by the user (no broker account is read). Market data per
instrument are price points with their own `known_at`; a valuation at `as_of` uses only points
with known_at <= as_of and session <= the UTC date of as_of; for one session the latest version
known by then wins (a later correction never changes an earlier snapshot).

Rules (never silently repaired):
* long-only holdings (quantity > 0); shorts / margin are not modelled -> INVALID;
* cash >= 0 in the base currency;
* a position without a usable price is NOT valued at 0: its value is unknown, the portfolio
  total and weights are then not computed (INSUFFICIENT_DATA) and the position is listed;
* a position in another currency is NOT_COMPARABLE (no FX conversion is modelled);
* a price older than MAX_PRICE_AGE_DAYS is used but flagged STALE_PRICE;
* market data marked UNVERIFIED are used for marks but flagged;
* RR-06: only a FINISHED daily bar (`is_final is True`) is a close. A bar of a session still
  running, or one whose final state is not stated (None), is never used as a close and is
  flagged; a non-bool `is_final` is INVALID. No trading calendar is needed: the data source
  states finality, the same way it states `known_at`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from types import MappingProxyType

from pqp.portfolio.types import CALIBRATION, Errors, NonFinite, Status, Trust, chk, worst

MAX_PRICE_AGE_DAYS = 7  # UNVALIDATED


@dataclass(frozen=True, slots=True)
class PricePoint:
    session: date  # exchange session the bar describes
    close: float  # > 0, on the instrument's declared price basis
    known_at: datetime  # when this value (or this revision) was known (timezone-aware)
    high: float | None = None
    low: float | None = None
    volume: float | None = None  # shares traded
    is_final: bool | None = None  # RR-06: True = finished session bar; None = unknown (not used)


@dataclass(frozen=True, slots=True)
class InstrumentData:
    instrument_id: int
    prices: tuple[PricePoint, ...]
    price_basis: str  # e.g. "SPLIT_DIVIDEND" - one consistent basis per series
    source: str
    currency: str = "USD"
    trust: Trust = Trust.VERIFIED


@dataclass(frozen=True, slots=True)
class Holding:
    instrument_id: int
    symbol: str
    quantity: float  # shares held, > 0 (long only)
    cost_basis: float | None = None  # per share, >= 0; None: unknown (no P&L)
    sector: str | None = None


@dataclass(frozen=True, slots=True)
class PortfolioInput:
    as_of: datetime  # timezone-aware decision time
    base_currency: str
    cash: float  # >= 0, base currency
    holdings: tuple[Holding, ...]
    market: Mapping[int, InstrumentData]
    source: str = "USER_SUPPLIED"


def utc_date(ts: datetime) -> date:
    return ts.astimezone(UTC).date()


def known_points(data: InstrumentData, as_of: datetime) -> list[PricePoint]:
    """PIT series: points known by as_of for sessions up to as_of; per session the latest known
    version; sorted by session. Points that are invalid are dropped here only after validation
    (validate_instrument) has already reported them."""
    cutoff = utc_date(as_of)
    best: dict[date, PricePoint] = {}
    for p in data.prices:
        if p.session > cutoff or p.known_at > as_of or p.is_final is not True:  # RR-06
            continue
        cur = best.get(p.session)
        if cur is None or p.known_at > cur.known_at:
            best[p.session] = p
    return [best[d] for d in sorted(best)]


def validate_instrument(d: InstrumentData) -> list[str]:
    e = Errors()
    p = f"market[{d.instrument_id}]"
    if not isinstance(d.prices, tuple):
        e.add(f"{p}.prices: must be a tuple")
        return e.items
    for i, pt in enumerate(d.prices):
        q = f"{p}.prices[{i}]"
        if not isinstance(pt.session, date) or isinstance(pt.session, datetime):
            e.add(f"{q}.session: must be a datetime.date")
        if not isinstance(pt.known_at, datetime) or pt.known_at.utcoffset() is None:
            e.add(f"{q}.known_at: must be a timezone-aware datetime")
        if pt.is_final is not None and not isinstance(pt.is_final, bool):  # RR-06: no truthiness
            e.add(f"{q}.is_final: must be a bool or None, got {pt.is_final!r}")
        ok = e.num(f"{q}.close", pt.close, 0.0, lo_open=True)
        for k in ("high", "low"):
            v = getattr(pt, k)
            if v is not None:
                ok = e.num(f"{q}.{k}", v, 0.0, lo_open=True) and ok
        if pt.volume is not None:
            e.num(f"{q}.volume", pt.volume, 0.0)
        if (ok and pt.high is not None and pt.low is not None
                and not pt.low <= pt.close <= pt.high):  # fmt: skip
            e.add(f"{q}: inconsistent high / low / close")
    for k in ("price_basis", "source", "currency"):
        if not isinstance(getattr(d, k), str) or not getattr(d, k).strip():
            e.add(f"{p}.{k}: MISSING")
    try:
        Trust(d.trust)
    except ValueError:
        e.add(f"{p}.trust: unknown {d.trust!r}")
    seen: dict[tuple[object, object], float] = {}
    for i, pt in enumerate(d.prices):  # R8-10: same session + same known_at, different close
        key = (pt.session, pt.known_at)
        if key in seen and seen[key] != pt.close:
            e.add(f"{p}.prices[{i}]: conflicts with another version known at the same time")
        seen.setdefault(key, pt.close)
    return e.items


def validate_input(inp: PortfolioInput) -> list[str]:
    e = Errors()
    if not isinstance(inp.as_of, datetime) or inp.as_of.utcoffset() is None:
        e.add("as_of: must be a timezone-aware datetime")
    if not isinstance(inp.base_currency, str) or not inp.base_currency.strip():
        e.add("base_currency: MISSING")
    e.num("cash", inp.cash, 0.0)
    if not isinstance(inp.holdings, tuple):
        e.add("holdings: must be a tuple")
        return e.items
    seen: set[int] = set()
    for i, h in enumerate(inp.holdings):
        q = f"holdings[{i}]"
        if not isinstance(h.instrument_id, int) or isinstance(h.instrument_id, bool):
            e.add(f"{q}.instrument_id: must be an int")
            continue
        if h.instrument_id in seen:
            e.add(f"{q}: duplicate instrument_id {h.instrument_id} (combine the lots)")
        seen.add(h.instrument_id)
        if not isinstance(h.symbol, str) or not h.symbol.strip():
            e.add(f"{q}.symbol: MISSING")
        e.num(f"{q}.quantity", h.quantity, 0.0, lo_open=True)  # shorts are not modelled
        if h.cost_basis is not None:
            e.num(f"{q}.cost_basis", h.cost_basis, 0.0)
    for k, d in inp.market.items() if isinstance(inp.market, Mapping) else ():
        if not isinstance(d, InstrumentData) or d.instrument_id != k:
            e.add(f"market[{k}]: key must equal InstrumentData.instrument_id")
            continue
        e.items += validate_instrument(d)
    if not isinstance(inp.market, Mapping):
        e.add("market: must be a mapping instrument_id -> InstrumentData")
    return e.items


@dataclass(frozen=True, slots=True)
class Position:
    instrument_id: int
    symbol: str
    quantity: float
    sector: str | None
    price: float | None
    price_session: date | None
    market_value: float | None  # None: unknown (never 0)
    weight: float | None  # of total portfolio value incl. cash
    cost_basis: float | None
    unrealized_pnl: float | None
    status: Status
    flags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    as_of: str
    base_currency: str
    status: Status
    cash: float
    total_value: float | None  # None unless every position is valued
    cash_weight: float | None
    positions: tuple[Position, ...]
    unvalued: tuple[str, ...]  # symbols without a usable value (reason in their flags)
    errors: tuple[str, ...]
    flags: tuple[str, ...]
    calibration: str = CALIBRATION
    sectors: Mapping[str, float] = field(default_factory=dict)  # weight by sector (if valued)


def _invalid(inp: PortfolioInput, errors: Sequence[str]) -> PortfolioSnapshot:
    as_of = inp.as_of.isoformat() if isinstance(inp.as_of, datetime) else str(inp.as_of)
    return PortfolioSnapshot(as_of, str(inp.base_currency), Status.INVALID_INPUT, 0.0, None,
                             None, (), (), tuple(errors), ())  # fmt: skip


def snapshot(inp: PortfolioInput) -> PortfolioSnapshot:
    errors = validate_input(inp)
    if errors:
        return _invalid(inp, errors)
    flags: list[str] = []
    rows: list[tuple[Holding, float | None, date | None, Status, list[str]]] = []
    for h in inp.holdings:
        f: list[str] = []
        d = inp.market.get(h.instrument_id)
        if d is None:
            rows.append((h, None, None, Status.INSUFFICIENT_DATA, ["NO_MARKET_DATA"]))
            continue
        if d.currency != inp.base_currency:
            why = f"CURRENCY_{d.currency}_NOT_{inp.base_currency}: no FX modelled"
            rows.append((h, None, None, Status.NOT_COMPARABLE, [why]))
            continue
        if Trust(d.trust) is Trust.UNVERIFIED:  # R8-02: a plain "UNVERIFIED" string counts too
            f.append("UNVERIFIED_MARKET_DATA")
        pts = known_points(d, inp.as_of)
        cutoff = utc_date(inp.as_of)
        open_bars = sorted({p.session for p in d.prices if p.is_final is not True
                            and p.known_at <= inp.as_of and p.session <= cutoff
                            and (not pts or p.session > pts[-1].session)})  # fmt: skip
        if open_bars:  # RR-06: a newer bar exists but is not final - never used as a close
            f.append(f"NOT_FINAL_BAR_IGNORED:{open_bars[-1].isoformat()}")
        if not pts:
            rows.append((h, None, None, Status.INSUFFICIENT_DATA, ["NO_PRICE_KNOWN_BY_AS_OF", *f]))
            continue
        last = pts[-1]
        if (utc_date(inp.as_of) - last.session).days > MAX_PRICE_AGE_DAYS:
            f.append(f"STALE_PRICE:{last.session.isoformat()}")
        # R8-01: a stale or UNVERIFIED mark is usable but never reported as plain OK
        rows.append((h, last.close, last.session, Status.PARTIAL if f else Status.OK, f))
    try:
        values = {h.instrument_id: chk(f"{h.symbol} market value", h.quantity * px)
                  for h, px, _, _, _ in rows if px is not None}  # fmt: skip
        unvalued = tuple(h.symbol for h, px, _, _, _ in rows if px is None)
        total: float | None = None
        if not unvalued:
            total = inp.cash
            for v in values.values():
                total = chk("total value", total + v)
        positions: list[Position] = []
        for h, px, sess, st, f in rows:
            mv = values.get(h.instrument_id)
            w = None if total is None or total <= 0 or mv is None else chk("weight", mv / total)
            pnl = None
            if mv is not None and h.cost_basis is not None and px is not None:
                pnl = chk(f"{h.symbol} unrealized P&L", (px - h.cost_basis) * h.quantity)
            positions.append(Position(h.instrument_id, h.symbol, h.quantity, h.sector, px, sess,
                                      mv, w, h.cost_basis, pnl, st, tuple(f)))  # fmt: skip
    except NonFinite as exc:
        return _invalid(inp, [str(exc)])
    if total is not None and total <= 0:
        flags.append("ZERO_TOTAL_VALUE: weights not computed")
    sectors: dict[str, float] = {}
    if total is not None and total > 0:
        for p in positions:
            key = p.sector or "UNKNOWN"
            sectors[key] = sectors.get(key, 0.0) + (p.weight or 0.0)
        if "UNKNOWN" in sectors:
            flags.append("SECTOR_UNKNOWN for some positions")
    if unvalued:
        flags.append(f"UNVALUED_POSITIONS: {', '.join(unvalued)} (value unknown, not 0)")
    flags += [f"{p.symbol}:{x}" for p in positions for x in p.flags]  # R8-01: visible at the top
    status = worst([p.status for p in positions] or [Status.OK])
    if unvalued:
        status = worst([status, Status.INSUFFICIENT_DATA])
    cash_w = None if total is None or total <= 0 else inp.cash / total
    return PortfolioSnapshot(inp.as_of.isoformat(), inp.base_currency, status, inp.cash, total,
                             cash_w, tuple(positions), unvalued, (), tuple(flags),
                             sectors=MappingProxyType(sectors))  # fmt: skip
