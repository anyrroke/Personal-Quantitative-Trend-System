"""Relative valuation (Phase 6, `relative-v1`, UNVALIDATED).

Company multiples: PE, Forward PE, PEG, PS, PB, EV/EBITDA, EV/Revenue, EV/FCF. A multiple whose
denominator is zero or negative (loss-making EPS, negative EBITDA / FCF / book value, negative
EV) is NOT_APPLICABLE - never zero, never a "cheap" number. Missing inputs -> MISSING.

Peer valuation uses ONLY peers supplied by the caller (nothing is invented: no synthetic
industry averages). A peer is comparable when sector, business model and currency all match
and its data was known at `as_of`; otherwise it is excluded with a reason. Fewer than
`MIN_PEERS` comparable peers with a positive multiple -> MISSING for that multiple. Implied
values use the peer median; each multiple is reported separately.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType

from pqp.valuation.contract import PitView
from pqp.valuation.params import CALIBRATION, MIN_HISTORY_OBS, MIN_PEERS
from pqp.valuation.types import NON_FINITE, Status, check_finite, finite

VERSION = "relative-v1"
MULTIPLES = ("pe", "forward_pe", "peg", "ps", "pb", "ev_ebitda", "ev_revenue", "ev_fcf")
EXTREME: Mapping[str, float] = MappingProxyType({
    "pe": 200.0, "forward_pe": 150.0, "peg": 5.0, "ps": 50.0, "pb": 50.0, "ev_ebitda": 100.0,
    "ev_revenue": 50.0, "ev_fcf": 200.0,
})  # fmt: skip


@dataclass(frozen=True, slots=True)
class Multiple:
    name: str
    value: float | None
    status: Status
    reason: str = ""
    extreme: bool = False


def _ratio(name: str, num: float | None, den: float | None, num_label: str,
           den_label: str) -> Multiple:  # fmt: skip
    if num is None or den is None:
        return Multiple(name, None, Status.MISSING,
                        f"missing {num_label if num is None else den_label}")  # fmt: skip
    if den <= 0:
        return Multiple(name, None, Status.NOT_APPLICABLE, f"{den_label} <= 0")
    if num <= 0:
        return Multiple(name, None, Status.NOT_APPLICABLE, f"{num_label} <= 0")
    v = num / den
    if not finite(v):
        return Multiple(name, None, Status.INVALID_INPUT, "ratio not finite")
    return Multiple(name, v, Status.OK, extreme=v > EXTREME[name])


def company_multiples(view: PitView) -> dict[str, Multiple]:
    if not view.applicable:
        return {n: Multiple(n, None, Status.NOT_APPLICABLE, "no company financial statements")
                for n in MULTIPLES}  # fmt: skip
    price, mc, ev = view.mkt("price"), view.market_cap(), view.enterprise_value()
    out = {
        "pe": _ratio("pe", price, view.eps(), "price", "EPS (loss-making: PE not meaningful)"),
        "forward_pe": _ratio("forward_pe", price, view.cur("forward_eps"), "price",
                             "forward EPS"),
        "ps": _ratio("ps", mc, view.cur("revenue"), "market cap", "revenue"),
        "pb": _ratio("pb", mc, view.cur("book_equity"), "market cap", "book equity"),
        "ev_ebitda": _ratio("ev_ebitda", ev, view.ebitda(), "enterprise value", "EBITDA"),
        "ev_revenue": _ratio("ev_revenue", ev, view.cur("revenue"), "enterprise value",
                             "revenue"),
        "ev_fcf": _ratio("ev_fcf", ev, view.fcf(), "enterprise value", "free cash flow"),
    }  # fmt: skip
    pe = out["pe"]
    g = view.growth("eps_diluted")
    g = g if g is not None else view.growth("eps")
    if pe.status is not Status.OK or pe.value is None:
        out["peg"] = Multiple("peg", None, pe.status, f"PE unavailable: {pe.reason}")
    elif g is None:
        out["peg"] = Multiple("peg", None, Status.MISSING, "EPS growth unavailable")
    elif g <= 0:
        out["peg"] = Multiple("peg", None, Status.NOT_APPLICABLE, "EPS growth <= 0")
    else:
        v = pe.value / (g * 100)
        ok = Multiple("peg", v, Status.OK, extreme=v > EXTREME["peg"])
        bad = Multiple("peg", None, Status.INVALID_INPUT, "ratio not finite")
        out["peg"] = ok if finite(v) else bad
    return {n: out[n] for n in MULTIPLES}


@dataclass(frozen=True, slots=True)
class Peer:
    symbol: str
    sector: str | None
    business_model: str | None
    currency: str
    multiples: Mapping[str, float | None]
    known_at: datetime | None  # when the peer's multiples were known

    def __post_init__(self) -> None:
        for k, v in self.multiples.items():
            if v is not None:
                check_finite(f"Peer {self.symbol} multiple {k}", v)
        if self.known_at is not None and (not isinstance(self.known_at, datetime)
                                          or self.known_at.utcoffset() is None):  # fmt: skip
            raise ValueError("Peer.known_at must be a timezone-aware datetime")  # R6-06


@dataclass(frozen=True, slots=True)
class ImpliedValue:
    multiple: str
    status: Status
    peer_median: float | None
    peers_used: tuple[str, ...]
    company_multiple: float | None
    premium_to_peers: float | None  # company multiple / peer median - 1
    implied_price: float | None
    reason: str = ""


@dataclass(frozen=True, slots=True)
class RelativeResult:
    status: Status
    multiples: Mapping[str, Multiple]
    implied: Mapping[str, ImpliedValue]
    fair_value_median: float | None  # median of OK implied prices across multiples
    peers_excluded: tuple[tuple[str, str], ...]  # (symbol, reason)
    version: str = VERSION
    calibration: str = CALIBRATION


def _midpoint(a: float, b: float) -> float:
    """(a + b) / 2 for finite a <= b without spurious overflow or underflow (P2-01).

    * opposite signs (a < 0 < b): |a + b| <= max(|a|, |b|), so a + b cannot overflow;
    * same sign: b - a cannot overflow and a + (b - a) / 2 stays within [a, b]; for a == b it is
      exactly a, so two tiny (subnormal) values are not halved to 0 first (the old a / 2 + b / 2
      returned 0.0 for [5e-324, 5e-324]). Halving the difference can only lose the last bit of a
      subnormal difference, i.e. ordinary rounding of a midpoint that is not representable."""
    if a < 0 < b:
        return (a + b) / 2
    return a + (b - a) / 2


def _median(xs: Sequence[float]) -> float:
    """Median of finite values; raises ValueError for an empty input or a NaN / +-Infinity (the
    callers only pass validated finite values, so this is a contract check, not a fallback)."""
    if not xs:
        raise ValueError("median of an empty sequence")
    if not all(finite(x) for x in xs):
        raise ValueError("median input must be finite numbers")
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else _midpoint(s[n // 2 - 1], s[n // 2])


def _per_share(view: PitView) -> Mapping[str, Callable[[float], float | None]]:
    shares, nd = view.diluted_shares(), view.net_debt()
    if shares is not None and (not finite(shares) or shares <= 0):
        shares = None  # R6-01: a negative / zero share count gives no per-share value

    def price_based(metric: float | None, per_share: bool) -> Callable[[float], float | None]:
        def f(m: float) -> float | None:
            if metric is None:
                return None
            if per_share:
                return m * metric
            return m * metric / shares if shares else None

        return f

    def ev_based(metric: float | None) -> Callable[[float], float | None]:
        def f(m: float) -> float | None:
            if metric is None or nd is None or not shares:
                return None
            return (m * metric - nd) / shares

        return f

    return {
        "pe": price_based(view.eps(), True),
        "forward_pe": price_based(view.cur("forward_eps"), True),
        "ps": price_based(view.cur("revenue"), False),
        "pb": price_based(view.cur("book_equity"), False),
        "ev_ebitda": ev_based(view.ebitda()),
        "ev_revenue": ev_based(view.cur("revenue")),
        "ev_fcf": ev_based(view.fcf()),
    }


def peer_valuation(view: PitView, peers: Sequence[Peer],
                   min_peers: int = MIN_PEERS) -> RelativeResult:  # fmt: skip
    mults = company_multiples(view)
    excluded: list[tuple[str, str]] = []
    usable: list[Peer] = []
    for p in peers:
        if p.symbol == view.symbol:
            excluded.append((p.symbol, "the company itself"))
        elif view.sector is None or view.business_model is None:
            excluded.append((p.symbol, "company sector / business model unknown"))
        elif (p.sector, p.business_model) != (view.sector, view.business_model):
            excluded.append((p.symbol, "different sector or business model: NOT_COMPARABLE"))
        elif p.currency != view.currency:
            excluded.append((p.symbol, "different currency: NOT_COMPARABLE"))
        elif p.known_at is not None and p.known_at > view.as_of:
            excluded.append((p.symbol, "peer data known after as_of"))
        elif p.known_at is None and view.mode == "HISTORICAL":
            excluded.append((p.symbol, "peer data has no known_at"))
        else:
            usable.append(p)
    converters = _per_share(view)
    implied: dict[str, ImpliedValue] = {}
    for name in MULTIPLES:
        own = mults[name]
        if name == "peg":
            implied[name] = ImpliedValue(
                name,
                Status.NOT_APPLICABLE,
                None,
                (),
                own.value,
                None,
                None,
                "PEG is reported, not converted to a price",
            )
            continue
        vals = [(p.symbol, v) for p in usable
                if (v := p.multiples.get(name)) is not None and finite(v) and v > 0]  # fmt: skip
        if len(vals) < min_peers:
            status = Status.NOT_COMPARABLE if peers and not usable else Status.MISSING
            implied[name] = ImpliedValue(name, status, None, tuple(s for s, _ in vals), own.value,
                                         None, None, f"{len(vals)} comparable peers < "
                                         f"{min_peers}")  # fmt: skip
            continue
        med = _median([v for _, v in vals])
        prem = own.value / med - 1 if own.value is not None else None
        if own.status is not Status.OK:
            implied[name] = ImpliedValue(name, own.status, med, tuple(s for s, _ in vals), None,
                                         None, None, own.reason)  # fmt: skip
            continue
        price = converters[name](med)
        if prem is not None and not finite(prem):  # e.g. a tiny peer median (V-21c premium)
            implied[name] = ImpliedValue(name, Status.INVALID_INPUT, med,
                                         tuple(s for s, _ in vals), own.value, None, None,
                                         f"{NON_FINITE}: premium to peers not "
                                         "representable")  # fmt: skip
        elif price is not None and not finite(price):
            implied[name] = ImpliedValue(name, Status.INVALID_INPUT, med,
                                         tuple(s for s, _ in vals), own.value, prem, None,
                                         "implied price not finite")  # fmt: skip
        elif price is None:
            implied[name] = ImpliedValue(
                name,
                Status.MISSING,
                med,
                tuple(s for s, _ in vals),
                own.value,
                prem,
                None,
                "net debt or shares missing",
            )
        elif price <= 0:
            implied[name] = ImpliedValue(name, Status.NOT_MEANINGFUL, med,
                                         tuple(s for s, _ in vals), own.value, prem, None,
                                         "implied equity value <= 0")  # fmt: skip
        else:
            implied[name] = ImpliedValue(name, Status.OK, med, tuple(s for s, _ in vals),
                                         own.value, prem, price)  # fmt: skip
    ok = [i.implied_price for i in implied.values() if i.implied_price is not None]
    fair = _median(ok) if ok else None
    if fair is not None and not finite(fair):  # defensive: never an OK result with inf / NaN
        return RelativeResult(Status.INVALID_INPUT, MappingProxyType(mults),
                              MappingProxyType(implied), None, tuple(excluded))  # fmt: skip
    status = Status.OK if ok else (Status.NOT_APPLICABLE if not view.applicable
                                   else Status.INSUFFICIENT_DATA)  # fmt: skip
    return RelativeResult(status, MappingProxyType(mults), MappingProxyType(implied), fair,
                          tuple(excluded))  # fmt: skip


@dataclass(frozen=True, slots=True)
class HistoryPercentile:
    multiple: str
    status: Status
    percentile: float | None
    observations: int
    reason: str = ""


def history_percentile(view: PitView, name: str, current: float | None,
                       min_obs: int = MIN_HISTORY_OBS) -> HistoryPercentile:  # fmt: skip
    """Where the current multiple sits in the company's own PIT history (needs min_obs points
    that were known by as_of; never back-filled from today's data)."""
    hist = [h.value for h in view.multiple_history
            if h.name == name and h.value is not None and finite(h.value)]  # fmt: skip
    if current is None or not finite(current):
        return HistoryPercentile(name, Status.MISSING, None, len(hist), "current multiple missing")
    if len(hist) < min_obs:
        return HistoryPercentile(name, Status.MISSING, None, len(hist),
                                 f"{len(hist)} PIT observations < {min_obs}")  # fmt: skip
    return HistoryPercentile(name, Status.OK, sum(1 for x in hist if x <= current) / len(hist),
                             len(hist))  # fmt: skip
