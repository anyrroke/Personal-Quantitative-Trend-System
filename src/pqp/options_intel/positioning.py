"""Positioning and flow: put / call ratios, gamma exposure (a POSITIONING PROXY - not actual
dealer positions), gamma flip, call / put walls, implied and earnings moves, unusual activity,
and trade-based flow (net premium, signed flow, large trades).

Gamma exposure convention (stated assumption, common industry proxy): dealers are assumed
long the calls and short the puts that customers hold, so GEX = sum(gamma * OI * 100 * S^2 *
0.01) over calls minus the same over puts, in currency per 1 % move of the underlying. Real
dealer inventories are not observable; every output says so."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from pqp.options_intel import bs
from pqp.options_intel.contracts import ChainSnapshot, OptionContract, year_fraction
from pqp.options_intel.vol import Metric, atm_iv, missing, nearest_expiry

MULTIPLIER = 100.0
GEX_NOTE = "MODEL_ESTIMATE / POSITIONING_PROXY: assumes dealers long calls, short puts"


def _sum(cs: Sequence[OptionContract], attr: str, call: bool) -> float | None:
    vals = [getattr(c, attr) for c in cs if c.is_call == call and getattr(c, attr) is not None]
    return float(sum(vals)) if vals else None


def put_call_ratios(snap: ChainSnapshot) -> dict[str, Metric]:
    cs = snap.usable
    out = {}
    for attr, name in (("volume", "put_call_volume_ratio"), ("open_interest", "put_call_oi_ratio")):
        p, c = _sum(cs, attr, False), _sum(cs, attr, True)
        f = f"sum(put {attr}) / sum(call {attr}), all listed expiries in the snapshot"
        if p is None or c is None or c <= 0:
            out[name] = missing(name, f, "ratio", f"NO_{attr.upper()}")
        else:
            n = sum(getattr(x, attr) is not None for x in cs)
            out[name] = Metric(
                name, p / c, f, "ratio", min(1.0, n / max(len(cs), 1)), {"puts": p, "calls": c}
            )
    return out


def _gex_at(
    cs: Sequence[OptionContract], spot: float, now: datetime, r: float, reprice: bool
) -> float:
    total = 0.0
    for c in cs:
        if c.open_interest is None or not c.open_interest:
            continue
        gamma = c.gamma
        if reprice:  # gamma at a hypothetical spot, from the contract's IV
            iv, t = c.implied_volatility, year_fraction(c.expiration_date, now)
            if iv is None or iv <= 0 or t <= 0:
                continue
            gamma = bs.greeks(c.is_call, spot, c.strike, t, r, 0.0, iv).gamma
        if gamma is None:
            continue
        sign = 1.0 if c.is_call else -1.0
        total += sign * gamma * c.open_interest * MULTIPLIER * spot * spot * 0.01
    return total


def gamma_exposure(snap: ChainSnapshot, now: datetime, r: float) -> Metric:
    f = "sum_calls(gamma*OI*100*S^2*1%) - sum_puts(...)"
    s = snap.underlying_price
    with_g = [c for c in snap.usable if c.gamma is not None and c.open_interest]
    if s is None or not with_g:
        return missing("gamma_exposure", f, "currency per 1% move", "NO_GAMMA_OR_OI")
    return Metric(
        "gamma_exposure",
        _gex_at(snap.usable, s, now, r, False),
        f,
        "currency per 1% move",
        min(1.0, len(with_g) / 40),
        {"contracts": len(with_g)},
        (GEX_NOTE,),
        ("POSITIONING_PROXY",),
    )


def gamma_flip(
    snap: ChainSnapshot, now: datetime, r: float, span: float = 0.15, steps: int = 61
) -> Metric:
    """Spot level where the proxy GEX changes sign, scanning +-15 % around the spot (Greeks
    re-priced from each contract's IV at every grid point)."""
    f = "root of GEX(S') over S' in [0.85 S, 1.15 S] (linear between grid points)"
    s = snap.underlying_price
    if s is None or not any(c.open_interest and c.implied_volatility for c in snap.usable):
        return missing("gamma_flip", f, "price", "NO_IV_OR_OI")
    grid = [s * (1 - span + 2 * span * i / (steps - 1)) for i in range(steps)]
    vals = [_gex_at(snap.usable, x, now, r, True) for x in grid]
    for (x0, g0), (x1, g1) in zip(
        zip(grid, vals, strict=True), zip(grid[1:], vals[1:], strict=True), strict=False
    ):
        if g0 == 0 or (g0 < 0) != (g1 < 0):
            flip = x0 if g0 == 0 else x0 + (x1 - x0) * (-g0) / (g1 - g0)
            return Metric(
                "gamma_flip",
                flip,
                f,
                "price",
                0.6,
                {"spot": s},
                (GEX_NOTE, "Black-Scholes gamma at each grid spot, IV held fixed"),
                ("POSITIONING_PROXY",),
            )
    return Metric(
        "gamma_flip",
        None,
        f,
        "price",
        0.6,
        {"spot": s},
        (GEX_NOTE,),
        ("NO_SIGN_CHANGE_WITHIN_15PCT", "POSITIONING_PROXY"),
    )


def walls(snap: ChainSnapshot, now: datetime, max_days: int = 45) -> dict[str, Metric]:
    """Strike with the largest call (put) open interest among expiries within 45 days."""
    near = [
        c
        for c in snap.usable
        if c.open_interest and 0 < year_fraction(c.expiration_date, now) * 365 <= max_days
    ]
    out = {}
    for call, name in ((True, "call_wall"), (False, "put_wall")):
        by: dict[float, float] = {}
        for c in near:
            if c.is_call == call:
                by[c.strike] = by.get(c.strike, 0.0) + float(c.open_interest or 0)
        f = f"argmax over strikes of summed {'call' if call else 'put'} OI (expiries <= 45 d)"
        if not by:
            out[name] = missing(name, f, "price", "NO_OPEN_INTEREST")
        else:
            k = max(by, key=lambda x: (by[x], -x if call else x))
            out[name] = Metric(
                name,
                k,
                f,
                "price",
                0.7,
                {"open_interest": by[k]},
                ("OI is a positioning proxy, not dealer inventory",),
            )
    return out


def straddle(snap: ChainSnapshot, expiry: date) -> float | None:
    """ATM straddle mid price at the strike nearest the spot (both sides need a mid)."""
    s = snap.underlying_price
    if s is None:
        return None
    strikes = sorted({c.strike for c in snap.usable if c.expiration_date == expiry})
    if not strikes:
        return None
    k = min(strikes, key=lambda x: abs(x - s))
    legs = {
        c.option_type: c.mid for c in snap.usable if c.expiration_date == expiry and c.strike == k
    }
    if legs.get("CALL") is None or legs.get("PUT") is None:
        return None
    return float(legs["CALL"] or 0) + float(legs["PUT"] or 0)


def implied_move(snap: ChainSnapshot, now: datetime, days: int = 30) -> Metric:
    f = "ATM straddle mid / spot (expiry nearest 30 d) - approx. 1-sigma move to expiry"
    e = nearest_expiry(snap, now, days)
    s = snap.underlying_price
    st = straddle(snap, e) if e else None
    if st is None or not s:
        return missing("implied_move", f, "fraction", "NO_TWO_SIDED_ATM_QUOTES")
    return Metric(
        "implied_move", st / s, f, "fraction", 0.8, {"expiry": e.isoformat() if e else None}
    )


def earnings_move(snap: ChainSnapshot, now: datetime, earnings: date | None) -> dict[str, Metric]:
    """Implied earnings move = straddle of the first expiry after the earnings date / spot;
    event premium = that expiry's total variance minus the base variance implied by the
    expiry before earnings (both from ATM IV), as a one-day move."""
    f1 = "straddle(first expiry after earnings) / spot"
    f2 = "sqrt(max(0, IV_after^2*T_after - IV_before^2*T_after)) (event-day variance)"
    if earnings is None:
        return {
            "earnings_implied_move": missing(
                "earnings_implied_move", f1, "fraction", "NO_EARNINGS_DATE"
            ),
            "event_premium": missing("event_premium", f2, "fraction", "NO_EARNINGS_DATE"),
        }
    es = sorted({c.expiration_date for c in snap.usable})
    after = next((e for e in es if e >= earnings), None)
    before = max((e for e in es if e < earnings and year_fraction(e, now) > 0), default=None)
    s = snap.underlying_price
    st = straddle(snap, after) if after else None
    em = (
        missing("earnings_implied_move", f1, "fraction", "NO_EXPIRY_AFTER_EARNINGS")
        if st is None or not s
        else Metric(
            "earnings_implied_move",
            st / s,
            f1,
            "fraction",
            0.7,
            {"earnings": earnings.isoformat(), "expiry": after.isoformat() if after else None},
        )
    )
    iv_a = atm_iv(snap, after) if after else None
    iv_b = atm_iv(snap, before) if before else None
    if iv_a is None or iv_b is None or after is None:
        ep = missing("event_premium", f2, "fraction", "NEED_ATM_IV_BEFORE_AND_AFTER")
    else:
        t = year_fraction(after, now)
        ep = Metric(
            "event_premium",
            math.sqrt(max(0.0, (iv_a**2 - iv_b**2) * t)),
            f2,
            "fraction",
            0.6,
            {"iv_after": iv_a, "iv_before": iv_b},
            ("flat base volatility between the two expiries",),
        )
    return {"earnings_implied_move": em, "event_premium": ep}


def unusual_activity(
    snap: ChainSnapshot, ratio: float = 3.0, min_volume: float = 500.0, top: int = 10
) -> list[dict[str, object]]:
    """Contracts whose session volume >= 3x open interest and >= 500 contracts (rule-based,
    UNCALIBRATED thresholds); direction unknown without trade-level aggressor data."""
    rows = []
    for c in snap.usable:
        if (
            c.volume
            and c.volume >= min_volume
            and c.open_interest is not None
            and (c.open_interest == 0 or c.volume / c.open_interest >= ratio)
        ):
            rows.append(
                {
                    "contract": c.contract_symbol,
                    "type": c.option_type,
                    "expiry": c.expiration_date.isoformat(),
                    "strike": c.strike,
                    "volume": c.volume,
                    "open_interest": c.open_interest,
                    "volume_oi": None if not c.open_interest else c.volume / c.open_interest,
                    "flags": ["FLOW_DIRECTION_UNCERTAIN", "UNCALIBRATED_THRESHOLDS"],
                }
            )
    rows.sort(key=lambda r: -float(r["volume"]))  # type: ignore[arg-type]
    return rows[:top]


@dataclass(frozen=True)
class OptionTrade:
    """One option print (time & sales)."""

    contract_symbol: str
    option_type: str
    strike: float
    expiration_date: date
    price: float
    size: float
    timestamp: datetime
    aggressor_side: str | None  # BUY / SELL / None (blank -> unknown)
    bid: float | None = None
    ask: float | None = None
    condition: str | None = None
    provider: str = ""


def classify_side(t: OptionTrade) -> str | None:
    """Vendor aggressor side first; otherwise the quote rule (price at / above ask = BUY, at /
    below bid = SELL); inside the spread or no quote -> None (FLOW_DIRECTION_UNCERTAIN)."""
    if t.aggressor_side in ("BUY", "SELL"):
        return t.aggressor_side
    if t.bid is not None and t.ask is not None and t.ask >= t.bid > 0:
        if t.price >= t.ask:
            return "BUY"
        if t.price <= t.bid:
            return "SELL"
    return None


def flow(trades: Sequence[OptionTrade], large_premium: float = 100_000.0) -> dict[str, object]:
    """Net premium and signed flow. Premium = price * size * 100. Sign: BUY call / SELL put =
    bullish (+), BUY put / SELL call = bearish (-). Trades with unknown side are counted
    separately and never signed."""
    signed = net_call = net_put = uncertain = 0.0
    large: list[dict[str, object]] = []
    n_known = n_unknown = 0
    for t in trades:
        prem = t.price * t.size * MULTIPLIER
        side = classify_side(t)
        if side is None:
            uncertain += prem
            n_unknown += 1
        else:
            n_known += 1
            s = 1.0 if side == "BUY" else -1.0
            if t.option_type == "CALL":
                net_call += s * prem
                signed += s * prem
            else:
                net_put += s * prem
                signed -= s * prem
        if prem >= large_premium:
            large.append(
                {
                    "contract": t.contract_symbol,
                    "premium": prem,
                    "side": side or "UNCERTAIN",
                    "time": t.timestamp.isoformat(),
                }
            )
    total = n_known + n_unknown
    flags = ["FLOW_DIRECTION_UNCERTAIN"] if n_unknown else []
    if total == 0:
        flags = ["NO_TRADES"]
    return {
        "trades": total,
        "classified": n_known,
        "unclassified": n_unknown,
        "net_call_premium": net_call,
        "net_put_premium": net_put,
        "signed_premium_flow": signed,
        "unclassified_premium": uncertain,
        "classified_share": n_known / total if total else None,
        "large_trades": sorted(large, key=lambda x: -float(x["premium"]))[:20],  # type: ignore[arg-type]
        "flags": flags,
        "formula": "premium = price*size*100; +BUY call, +SELL put, -BUY put, -SELL call; "
        "side = vendor aggressor, else quote rule, else unclassified",
    }
