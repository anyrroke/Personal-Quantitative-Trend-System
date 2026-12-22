"""Design section 4: deep out-of-the-money calls on one underlying (stock or index ETF).

Deep OTM = call delta <= 0.10, or strike >= spot x (1 + 2 sigma sqrt(T)) with sigma = the
expiry's ATM IV. Delta is the vendor / model delta on the contract; when missing it is
computed with Black-Scholes from the contract's IV (q = the given dividend yield).

Flags (edge-v1, UNVALIDATED):
  DEEP_OTM_CALL_SPECULATION  volume / OI >= 3, volume >= 500, premium traded >= USD 50 000
  DEEP_OTM_CALL_OVERPRICED   smile z >= 2 (see iv_rich) - research for the selling side
  FLOW_DIRECTION_UNCERTAIN   always: without trade-level aggressor data nobody can tell
                             buyers opening from sellers opening."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

from pqp.options_edge.common import days_to, years_to
from pqp.options_edge.iv_rich import Z_RICH, smile_points
from pqp.options_intel import bs
from pqp.options_intel.contracts import ChainSnapshot, OptionContract
from pqp.options_intel.vol import atm_iv

MAX_DELTA = 0.10
SIGMAS = 2.0
SPEC_VOL_OI, SPEC_VOLUME, SPEC_PREMIUM = 3.0, 500.0, 50_000.0
# 0-6 day contracts are excluded by default: a call 1 % out of the money with two days left
# has delta < 0.10 but is not "deep" in the everyday sense, and such lottery tickets would
# crowd out the list (pass min_days=0 to see them).
MIN_DAYS = 7.0


@dataclass(frozen=True)
class DeepOtmCall:
    contract: str
    expiry: date
    days: float
    strike: float
    otm_pct: float
    delta: float | None
    iv: float | None
    smile_z: float | None
    volume: float | None
    open_interest: float | None
    volume_oi: float | None
    premium_traded: float | None  # volume x price x 100 (price = mid, else last)
    flags: tuple[str, ...]


def _delta(c: OptionContract, spot: float, t: float, r: float, q: float) -> float | None:
    if c.delta is not None and math.isfinite(c.delta):
        return c.delta
    iv = c.implied_volatility
    if not iv or t <= 0:
        return None
    try:
        return bs.greeks(True, spot, c.strike, t, r, q, iv).delta
    except ValueError:
        return None


def scan(
    snap: ChainSnapshot, now: datetime, r: float, q: float = 0.0, min_days: float = MIN_DAYS
) -> list[DeepOtmCall]:
    spot = snap.underlying_price
    if not spot:
        return []
    z_of = {p.contract.contract_symbol: p.z for p in smile_points(snap)}
    atm: dict[date, float | None] = {}
    out = []
    for c in snap.usable:
        if not c.is_call or c.strike <= spot:
            continue
        d, t = days_to(c.expiration_date, now), years_to(c.expiration_date, now)
        if d < min_days:
            continue
        if c.expiration_date not in atm:
            atm[c.expiration_date] = atm_iv(snap, c.expiration_date)
        sigma = atm[c.expiration_date]
        delta = _delta(c, spot, t, r, q)
        by_delta = delta is not None and delta <= MAX_DELTA
        by_sigma = sigma is not None and c.strike >= spot * (1 + SIGMAS * sigma * math.sqrt(t))
        if not (by_delta or by_sigma):
            continue
        price = c.mid if c.mid is not None else c.last
        vol_oi = c.volume / c.open_interest if c.volume and c.open_interest else None
        traded = c.volume * price * 100.0 if c.volume and price else None
        z = z_of.get(c.contract_symbol)
        flags = ["FLOW_DIRECTION_UNCERTAIN"]
        if not by_delta:
            flags.append("SELECTED_BY_SIGMA_DISTANCE")
        speculative = (
            vol_oi is not None and vol_oi >= SPEC_VOL_OI
            and (c.volume or 0) >= SPEC_VOLUME
            and traded is not None and traded >= SPEC_PREMIUM
        )  # fmt: skip
        if speculative or (c.open_interest == 0 and (c.volume or 0) >= SPEC_VOLUME):
            flags.append("DEEP_OTM_CALL_SPECULATION")
        if z is not None and z >= Z_RICH:
            flags.append("DEEP_OTM_CALL_OVERPRICED")
        out.append(
            DeepOtmCall(c.contract_symbol, c.expiration_date, round(d, 2), c.strike,
                        c.strike / spot - 1.0, delta, c.implied_volatility, z, c.volume,
                        c.open_interest, vol_oi, traded, tuple(flags))
        )  # fmt: skip
    out.sort(key=lambda x: -(x.premium_traded or 0.0))
    return out
