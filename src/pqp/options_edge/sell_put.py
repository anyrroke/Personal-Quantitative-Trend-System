"""Design section 3: does selling a put have a higher or lower win rate than its price implies?

A probability computed from the option's own IV is just the premium restated - no edge by
itself. The edge comes from implied volatility above the volatility that then happens, so two
probabilities of finishing above break-even (K - premium) are compared, both with the same
risk-neutral drift r - q so that only the volatility differs:

  P_IV  with sigma = the contract's IV
  P_RV  with sigma = forecast realised volatility = mean(RV20, RV60); when earnings fall inside
        the window the variance gains a jump term (typical |move| / sqrt(2/pi))^2 - without a
        typical earnings move the row is NO_CALL (an earnings put is never judged blind).

  edge  dP = P_RV - P_IV
  EV    premium - Black-Scholes put value at the forecast volatility (per share; x100 per
        contract); return on cash-secured capital = EV / K.

Verdict (edge-v1, UNVALIDATED): dP >= +3 % and EV > 0 -> WIN_RATE_HIGHER; dP <= -3 % ->
WIN_RATE_LOWER; otherwise NEUTRAL. NO_CALL when the contract is illiquid, has no IV or mid,
is outside 7-60 days, or the realised volatility is unknown. European exercise assumed
(AMERICAN_EXERCISE_IGNORED)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime

from pqp.options_edge.common import (
    DEFAULT_LIQUIDITY,
    Liquidity,
    days_to,
    illiquid_reasons,
    prob_above,
    years_to,
)
from pqp.options_intel import bs
from pqp.options_intel.contracts import ChainSnapshot, OptionContract

EDGE = 0.03
MIN_DAYS, MAX_DAYS = 7.0, 60.0
ABS_MOVE_TO_SIGMA = math.sqrt(math.pi / 2.0)  # E|X| = sigma * sqrt(2/pi) for a normal move


@dataclass(frozen=True)
class SellPutRow:
    contract: str
    expiry: date
    days: float
    strike: float
    premium: float | None
    break_even: float | None
    iv: float | None
    forecast_vol: float | None
    p_iv: float | None
    p_rv: float | None
    edge: float | None
    ev_per_contract: float | None
    return_on_capital: float | None
    annualized_yield: float | None
    verdict: str  # WIN_RATE_HIGHER / WIN_RATE_LOWER / NEUTRAL / NO_CALL
    reasons: tuple[str, ...]


def forecast_vol(rv20: float | None, rv60: float | None) -> float | None:
    vals = [v for v in (rv20, rv60) if v is not None and math.isfinite(v) and v > 0]
    return sum(vals) / len(vals) if vals else None


def judge(
    c: OptionContract,
    now: datetime,
    spot: float | None,
    r: float,
    q: float,
    vol_forecast: float | None,
    earnings: date | None = None,
    earnings_move: float | None = None,
    liquidity: Liquidity = DEFAULT_LIQUIDITY,
) -> SellPutRow:
    d, t = days_to(c.expiration_date, now), years_to(c.expiration_date, now)
    iv, prem = c.implied_volatility, c.mid
    reasons: list[str] = ["AMERICAN_EXERCISE_IGNORED"]
    blocked = illiquid_reasons(c, liquidity)
    if not (MIN_DAYS <= d <= MAX_DAYS):
        blocked.append("OUTSIDE_7_60_DAYS")
    if not iv or not math.isfinite(iv):
        blocked.append("NO_IV")
    if not spot:
        blocked.append("NO_UNDERLYING_PRICE")
    if vol_forecast is None:
        blocked.append("NO_REALISED_VOL")
    in_window = earnings is not None and now.date() <= earnings <= c.expiration_date
    if in_window:
        reasons.append("EARNINGS_IN_WINDOW")
        if not earnings_move:
            blocked.append("EARNINGS_MOVE_UNKNOWN")
    be = None if prem is None else c.strike - prem
    if be is not None and be <= 0:
        blocked.append("NON_POSITIVE_BREAK_EVEN")
    annual = None if prem is None or be is None or be <= 0 or d <= 0 else prem / be * 365.0 / d

    def row(
        verdict: str = "NO_CALL",
        fv: float | None = None,
        p_iv: float | None = None,
        p_rv: float | None = None,
        ev: float | None = None,
    ) -> SellPutRow:
        edge = None if p_iv is None or p_rv is None else p_rv - p_iv
        return SellPutRow(
            c.contract_symbol,
            c.expiration_date,
            round(d, 2),
            c.strike,
            prem,
            be,
            iv,
            fv,
            p_iv,
            p_rv,
            edge,
            None if ev is None else ev * 100.0,
            None if ev is None else ev / c.strike,
            annual,
            verdict,
            tuple(reasons + blocked),
        )

    if blocked or prem is None or be is None or iv is None or spot is None or vol_forecast is None:
        return row()
    var = vol_forecast * vol_forecast * t
    if in_window and earnings_move:
        var += (earnings_move * ABS_MOVE_TO_SIGMA) ** 2
    sig_rv = math.sqrt(var / t)
    p_iv = prob_above(spot, be, t, iv, r - q)
    p_rv = prob_above(spot, be, t, sig_rv, r - q)
    if p_iv is None or p_rv is None:
        return row()
    ev = prem - bs.price(False, spot, c.strike, t, r, q, sig_rv)
    edge = p_rv - p_iv
    if edge >= EDGE and ev > 0:
        verdict = "WIN_RATE_HIGHER"
    elif edge <= -EDGE:
        verdict = "WIN_RATE_LOWER"
    else:
        verdict = "NEUTRAL"
    return row(verdict, sig_rv, p_iv, p_rv, ev)


def scan(
    snap: ChainSnapshot,
    now: datetime,
    r: float,
    q: float,
    rv20: float | None,
    rv60: float | None,
    earnings: date | None = None,
    earnings_move: float | None = None,
    max_otm: float = 0.25,
) -> list[SellPutRow]:
    """Every put from 25 % below spot up to spot (out of / at the money), best edge first."""
    spot = snap.underlying_price
    fv = forecast_vol(rv20, rv60)
    rows = [
        judge(c, now, spot, r, q, fv, earnings, earnings_move)
        for c in snap.usable
        if not c.is_call and spot and spot * (1 - max_otm) <= c.strike <= spot
    ]
    rows.sort(key=lambda x: (x.edge is None, -(x.edge or 0.0)))
    return rows
