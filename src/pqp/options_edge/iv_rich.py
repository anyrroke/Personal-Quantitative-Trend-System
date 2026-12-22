"""Design section 2: is one contract's implied volatility far above "average"?

Three per-contract yardsticks (the fourth, the contract's own history, needs the daily IV
archive and is reported at underlying level by report.py):

* smile   - IV minus the leave-one-out smile value at the same strike: linear interpolation in
            log-moneyness between the nearest lower and higher strikes of the same expiry and
            type (never extrapolated); the residual becomes a robust z-score within that
            expiry / type (median and MAD of all residuals, at least 5 of them).
* iv30    - IV / the underlying's 30-day constant-maturity IV.
* rv20    - IV / the underlying's 20-day realised volatility.

Flags (edge-v1, UNVALIDATED): IV_RICH = smile z >= 2 and residual >= 5 vol points;
IV_RICH_VS_RV = IV / RV20 >= 1.5; EARNINGS_IN_WINDOW when earnings fall on or before expiry.
Illiquid and in-the-money contracts are shown but never flagged: their IV is not trustworthy
(an ITM option is mostly intrinsic value, so a cent of quote noise moves its IV a lot)."""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from pqp.options_edge.common import DEFAULT_LIQUIDITY, Liquidity, days_to, illiquid_reasons
from pqp.options_intel.contracts import ChainSnapshot, OptionContract

Z_RICH = 2.0
MIN_RESIDUAL = 0.05  # 5 vol points
RV_RICH = 1.5
MIN_GROUP = 5
MAD_SCALE = 1.4826  # MAD -> standard deviation for normal data


@dataclass(frozen=True)
class SmilePoint:
    contract: OptionContract
    fair_iv: float | None  # leave-one-out smile value; None at the wings (no extrapolation)
    residual: float | None  # IV - fair_iv
    z: float | None  # robust z of the residual within its expiry / type


@dataclass(frozen=True)
class RichIvRow:
    contract: str
    type: str
    expiry: date
    days: float
    strike: float
    iv: float
    fair_iv: float | None
    residual: float | None
    smile_z: float | None
    iv_over_iv30: float | None
    iv_over_rv20: float | None
    liquid: bool
    flags: tuple[str, ...]


def _iv(c: OptionContract) -> float | None:
    v = c.implied_volatility
    return v if v is not None and math.isfinite(v) and v > 0 else None


def smile_points(snap: ChainSnapshot) -> list[SmilePoint]:
    """Leave-one-out smile residuals for every contract with an IV and a two-sided quote."""
    spot = snap.underlying_price
    groups: dict[tuple[date, str], list[OptionContract]] = defaultdict(list)
    for c in snap.usable:
        if _iv(c) is not None and c.mid is not None:
            groups[(c.expiration_date, c.option_type)].append(c)
    out: list[SmilePoint] = []
    for cs in groups.values():
        cs.sort(key=lambda c: c.strike)
        fair: list[float | None] = []
        for i, c in enumerate(cs):
            if 0 < i < len(cs) - 1 and spot:
                lo, hi = cs[i - 1], cs[i + 1]
                x0, x1, x = (math.log(k.strike / spot) for k in (lo, hi, c))
                w = (x - x0) / (x1 - x0) if x1 != x0 else 0.5
                fair.append((1 - w) * (_iv(lo) or 0.0) + w * (_iv(hi) or 0.0))
            else:
                fair.append(None)
        res = [None if f is None else (_iv(c) or 0.0) - f for c, f in zip(cs, fair, strict=True)]
        known = [r for r in res if r is not None]
        med = statistics.median(known) if len(known) >= MIN_GROUP else None
        mad = (
            MAD_SCALE * statistics.median(abs(r - med) for r in known) if med is not None else None
        )
        for c, f, r in zip(cs, fair, res, strict=True):
            z = None if r is None or med is None or not mad else (r - med) / mad
            out.append(SmilePoint(c, f, r, z))
    return out


def rich_iv(
    snap: ChainSnapshot,
    now: datetime,
    iv30: float | None,
    rv20: float | None,
    earnings: date | None = None,
    liquidity: Liquidity = DEFAULT_LIQUIDITY,
    min_days: float = 1.0,
) -> list[RichIvRow]:
    rows = []
    for p in smile_points(snap):
        c, iv = p.contract, _iv(p.contract)
        d = days_to(c.expiration_date, now)
        if iv is None or d < min_days:
            continue
        reasons = illiquid_reasons(c, liquidity)
        flags: list[str] = list(reasons)
        liquid = not reasons
        spot = snap.underlying_price
        itm = spot is not None and spot > 0 and (c.strike < spot if c.is_call else c.strike > spot)
        if itm:
            flags.append("IN_THE_MONEY")
        r_iv30 = iv / iv30 if iv30 else None
        r_rv = iv / rv20 if rv20 else None
        if liquid and not itm:
            z, res = p.z, p.residual
            if z is not None and res is not None and z >= Z_RICH and res >= MIN_RESIDUAL:
                flags.append("IV_RICH")
            if r_rv is not None and r_rv >= RV_RICH:
                flags.append("IV_RICH_VS_RV")
        if earnings is not None and now.date() <= earnings <= c.expiration_date:
            flags.append("EARNINGS_IN_WINDOW")
        rows.append(
            RichIvRow(c.contract_symbol, c.option_type, c.expiration_date, round(d, 2), c.strike,
                      iv, p.fair_iv, p.residual, p.z, r_iv30, r_rv, liquid, tuple(flags))
        )  # fmt: skip
    rows.sort(key=lambda r: -(r.smile_z if r.smile_z is not None else -math.inf))
    return rows


def flagged(rows: Sequence[RichIvRow], flag: str = "IV_RICH") -> list[RichIvRow]:
    return [r for r in rows if flag in r.flags]
