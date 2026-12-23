"""Module 8 - options portfolio risk (`options-risk-v1`).

Per option position (n contracts, signed: + bought, - written; m = the contract's real
multiplier; S = underlying price; Greeks per share):
    delta exposure (shares)   D = delta x m x n          dollar delta = D x S
    gamma ($ per 1% move)     G = gamma x m x n x S^2 x 0.01   (change of dollar delta)
    vega  ($ per vol point)   V = vega x m x n           (vega per 1 vol point, per share)
    theta ($ per day)         T = theta x m x n
    notional                  m x |n| x S
    premium (market value)    price x m x n              (reported, NEVER used as the exposure)
Greeks come from the vendor when supplied (VENDOR); otherwise they are computed with
Black-Scholes from the contract's implied volatility (MODEL_FROM_IV). With neither, the position
is INSUFFICIENT_DATA: no Greek is invented. American exercise is ignored (BS assumption).

Scenario grid: every (spot move, relative IV change) pair is FULLY REPRICED,
    P&L = (BS(S (1 + ds), K, T, r, q, iv (1 + dv)) - BS(S, K, T, r, q, iv)) x m x n
plus stock / ETF positions in the same underlying (linear). Surface shocks:
    parallel  iv' = iv (1 + dv)
    term      iv' = iv (1 + dv sqrt(30 / days))  (short expiries move more)
    skew      iv' = iv (1 + dv min(1, 4 max(0, (S - K) / S)))  (strikes below spot steepen)
Concentration by expiry and by (underlying, strike).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from pqp.options_intel import bs
from pqp.portfolio_risk.common import INSUFFICIENT_DATA, OK, PARTIAL, finite

VERSION = "options-risk-v1"
SPOT_GRID = (-0.20, -0.10, -0.05, 0.0, 0.05, 0.10, 0.20)
IV_GRID = (-0.50, -0.25, 0.0, 0.25, 0.50, 1.00)


@dataclass(frozen=True)
class OptionPosition:
    code: str
    underlying: str
    right: str  # C | P
    strike: float
    expiry: date
    contracts: float  # signed
    multiplier: float
    spot: float | None
    iv: float | None  # decimal
    price: float | None = None  # per share (quote mid / last)
    vendor_delta: float | None = None
    vendor_gamma: float | None = None
    vendor_vega: float | None = None  # per vol point
    vendor_theta: float | None = None  # per day
    rate: float = 0.0
    dividend_yield: float = 0.0
    quote_time: str | None = None
    source: str = ""

    def years(self, today: date) -> float:
        return max((self.expiry - today).days, 0) / 365.0


@dataclass(frozen=True)
class Exposure:
    """A repriceable option position for the risk engine and stress tests."""

    code: str
    underlying: str
    position: OptionPosition
    today: date
    nav: float

    def reprice(self, spot_return: float, iv_shift: float = 0.0) -> float:
        p = self.position
        t = p.years(self.today)
        if p.spot is None or p.iv is None or t <= 0:
            return 0.0
        call = p.right == "C"
        s1 = max(p.spot * (1 + spot_return), 1e-9)
        v1 = max(p.iv * (1 + iv_shift), 1e-4)
        base = bs.price(call, p.spot, p.strike, t, p.rate, p.dividend_yield, p.iv)
        new = bs.price(call, s1, p.strike, t, p.rate, p.dividend_yield, v1)
        return (new - base) * p.multiplier * p.contracts / self.nav

    def pnl(self, spot_return: float) -> float:
        return self.reprice(spot_return, 0.0)


def greeks(p: OptionPosition, today: date) -> dict[str, Any]:
    t = p.years(today)
    vendor = [p.vendor_delta, p.vendor_gamma, p.vendor_vega, p.vendor_theta]
    if all(v is not None and finite(v) for v in vendor):
        d, g, v, th = (float(x) for x in vendor)  # type: ignore[arg-type]
        source = "VENDOR"
    elif p.spot and p.iv and t > 0 and finite(p.iv) and p.iv > 0:
        gk = bs.greeks(p.right == "C", p.spot, p.strike, t, p.rate, p.dividend_yield, p.iv)
        d, g, v, th = gk.delta, gk.gamma, gk.vega, gk.theta
        source = "MODEL_FROM_IV"
    else:
        reason = "expired" if t <= 0 else "no vendor Greeks and no implied volatility"
        return {"status": INSUFFICIENT_DATA, "source": None, "reason": reason}
    return {"status": OK, "source": source, "delta": d, "gamma": g, "vega": v, "theta": th}


def analyse(positions: Sequence[OptionPosition], stock_qty: Mapping[str, float],
            nav: float, today: date) -> dict[str, Any]:  # fmt: skip
    rows = []
    agg: dict[str, dict[str, float]] = {}
    by_exp: dict[str, dict[str, Any]] = {}
    by_strike: dict[str, dict[str, float]] = {}
    missing = []
    for p in positions:
        g = greeks(p, today)
        m, n = p.multiplier, p.contracts
        row: dict[str, Any] = {
            "code": p.code, "underlying": p.underlying, "right": p.right, "strike": p.strike,
            "expiry": p.expiry, "contracts": n, "multiplier": m, "side": "LONG" if n > 0 else
            "SHORT", "spot": p.spot, "iv": p.iv, "greeks_source": g.get("source"),
            "premium_value": p.price * m * n if p.price is not None else None,
            "notional": m * abs(n) * p.spot if p.spot else None, "status": g["status"],
            "quote_time": p.quote_time, "source": p.source,
        }  # fmt: skip
        if g["status"] != OK or p.spot is None:
            row["reason"] = g.get("reason", "no underlying price")
            missing.append(p.code)
            rows.append(row)
            continue
        s = p.spot
        row |= {
            "delta_shares": g["delta"] * m * n, "dollar_delta": g["delta"] * m * n * s,
            "dollar_gamma_1pct": g["gamma"] * m * n * s * s * 0.01,
            "vega_per_vol_point": g["vega"] * m * n, "theta_per_day": g["theta"] * m * n,
        }  # fmt: skip
        rows.append(row)
        a = agg.setdefault(p.underlying, {"dollar_delta": 0.0, "dollar_gamma_1pct": 0.0,
                                          "vega_per_vol_point": 0.0, "theta_per_day": 0.0,
                                          "notional": 0.0})  # fmt: skip
        for k in ("dollar_delta", "dollar_gamma_1pct", "vega_per_vol_point", "theta_per_day"):
            a[k] += row[k]
        a["notional"] += row["notional"]
        e = by_exp.setdefault(p.expiry.isoformat(), {"contracts": 0.0, "abs_dollar_delta": 0.0,
                                                     "abs_vega": 0.0})  # fmt: skip
        e["contracts"] += abs(n)
        e["abs_dollar_delta"] += abs(row["dollar_delta"])
        e["abs_vega"] += abs(row["vega_per_vol_point"])
        k_ = f"{p.underlying} {p.strike:g}"
        st = by_strike.setdefault(k_, {"contracts": 0.0, "abs_dollar_delta": 0.0})
        st["contracts"] += abs(n)
        st["abs_dollar_delta"] += abs(row["dollar_delta"])
    for u, a in agg.items():
        spot = next((p.spot for p in positions if p.underlying == u and p.spot), None)
        stock = stock_qty.get(u, 0.0) * (spot or 0.0)
        a["stock_dollar_delta"] = stock
        a["total_dollar_delta"] = a["dollar_delta"] + stock
        a["delta_exposure_of_nav"] = a["total_dollar_delta"] / nav if nav else math.nan
    tot_exp = sum(e["abs_dollar_delta"] for e in by_exp.values())
    for e in by_exp.values():
        e["share_of_abs_delta"] = e["abs_dollar_delta"] / tot_exp if tot_exp else None
    exps = [Exposure(p.code, p.underlying, p, today, nav) for p in positions
            if p.code not in missing and p.spot and p.iv]  # fmt: skip
    grid = _grid(exps, positions, stock_qty, nav)
    return {
        "version": VERSION, "positions": rows, "by_underlying": agg,
        "by_expiry": dict(sorted(by_exp.items())), "by_strike": by_strike,
        "missing": missing,
        "status": OK if not missing else (PARTIAL if len(missing) < len(positions)
                                          else INSUFFICIENT_DATA),
        "scenario_grid": grid,
        "surface_shocks": _surface(exps, nav),
        "note": "exposure is measured by Greeks and full repricing, never by premium value",
    }  # fmt: skip


def _grid(exps: Sequence[Exposure], positions: Sequence[OptionPosition],
          stock_qty: Mapping[str, float], nav: float) -> dict[str, Any]:  # fmt: skip
    if not exps:
        return {
            "spot": list(SPOT_GRID),
            "iv": list(IV_GRID),
            "pnl": [],
            "status": INSUFFICIENT_DATA,
        }
    spots = {p.underlying: p.spot for p in positions if p.spot}
    table = []
    for ds in SPOT_GRID:
        row = []
        for dv in IV_GRID:
            v = sum(e.reprice(ds, dv) for e in exps)
            v += sum(stock_qty.get(u, 0.0) * s * ds / nav for u, s in spots.items() if s)
            row.append(v)
        table.append(row)
    return {"spot": list(SPOT_GRID), "iv": list(IV_GRID), "pnl": table,
            "unit": "fraction of NAV", "status": OK,
            "includes": "options fully repriced + stock / ETF in the same underlyings"}  # fmt: skip


def _surface(exps: Sequence[Exposure], nav: float, dv: float = 0.25) -> dict[str, Any]:
    if not exps:
        return {}
    par = sum(e.reprice(0.0, dv) for e in exps)
    term = 0.0
    skew = 0.0
    for e in exps:
        p = e.position
        days = max((p.expiry - e.today).days, 1)
        term += e.reprice(0.0, dv * math.sqrt(30 / days))
        if p.spot:
            otm_put = max(0.0, (p.spot - p.strike) / p.spot)
            skew += e.reprice(0.0, dv * min(1.0, 4 * otm_put))
    return {"shift": dv, "parallel": par, "term_short_end": term, "put_skew": skew,
            "unit": "fraction of NAV"}  # fmt: skip
