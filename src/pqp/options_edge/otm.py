"""OTM / Deep OTM classification engine and Deep OTM scanner (otm-scan-v1, 2026-12-22).

Design: docs/project/otm-classification-engine-design.md. Pure, deterministic Python: the same
contracts, spot, clock and history give the same rows. No LLM, no network, no storage here.

Per contract
  * price state from strike vs spot (an ATM band of +-ATM_BAND around the spot):
      call ITM  strike < spot,  put ITM  strike > spot.  An ITM contract is never labelled OTM.
  * OTM% (0 for ITM):  call max(0, (K - S) / S) x 100,  put max(0, (S - K) / S) x 100
    moneyness:          call S / K,                     put K / S
  * delta class from the contract's REAL delta (vendor; or Black-Scholes from the vendor IV,
    labelled MODEL_COMPUTED - never from the strike distance). |delta| 0.40-0.60 = NEAR_ATM;
    on the OTM side |delta| 0.20-0.40 OTM, 0.10-0.20 DEEP_OTM, 0.05-0.10 VERY_DEEP_OTM,
    < 0.05 EXTREME_OTM; on the ITM side the same bands apply to 1 - |delta| (ITM, DEEP_ITM ...).
    The side is the price state; a delta that disagrees with it is flagged, not obeyed.
    No delta -> DELTA_UNAVAILABLE and classification UNCLASSIFIED.
  * DTE = expiration date - today, both as New York calendar dates; buckets 0-7, 8-30, 31-60,
    61-90, 90+; past expiries are excluded (counted), 0 DTE is flagged.
  * premium: unit price = mid of a valid two-sided quote, else the last trade (flagged); day
    premium = volume x last trade price x multiplier (an approximation: the day's VWAP is not
    delivered). Single-trade premium needs time & sales, which no configured feed delivers.
  * buyer risk: max loss = unit price x multiplier; breakeven call K + p, put K - p; distance
    to breakeven and to the strike in % of spot; bid/ask spread % of mid; liquidity risk.
    Delta is NOT a probability of profit (flag DELTA_IS_NOT_PROBABILITY on every row).

Scanner signals (rules in OtmConfig, all UNCALIBRATED research heuristics)
  LOW_DELTA_LARGE_CALL / LOW_DELTA_LARGE_PUT   |delta| < 0.10 and day premium >= large_premium
  OTM_VOLUME_SURGE        OTM, volume >= surge_min_volume and volume / OI >= surge_vol_oi
  VOLUME_ABOVE_HISTORY    volume >= history_ratio x mean volume of earlier sessions (history)
  OI_CHANGE               |OI - previous OI| >= oi_change_min and >= oi_change_ratio x previous
  STRIKE_CLUSTER          >= cluster_min OTM strikes of one type with OTM_VOLUME_SURGE
  CONSECUTIVE_STRIKES     >= cluster_min adjacent listed strikes of one expiry / type active
  IV_JUMP                 IV - previous IV >= iv_jump_abs, or >= iv_jump_rel x previous IV
  PRICE_AND_VOLUME_SPIKE  deep OTM, price >= (1 + price_jump) x previous close and vol/OI >= 1
History-based rules use only sessions strictly before the chain's session (point in time); with
no history they are NOT_EVALUATED (listed), never assumed quiet.

Activity: LARGE (day premium >= large_premium), UNUSUAL (any signal), else NORMAL; tag
POSSIBLE_MULTI_LEG when another contract of the same expiry traded a near-identical volume.
Direction is UNKNOWN unless the feed delivers the trade aggressor side and the contract is not
a possible multi-leg: call volume is not "bullish institutions", put volume is not "bearish"."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pqp.options_intel import bs
from pqp.options_intel.contracts import Basis, OptionContract, Quality

VERSION = "otm-scan-v1"
NEW_YORK = ZoneInfo("America/New_York")
DEFAULT_MULTIPLIER = 100.0
MULTILEG_WINDOW = 10
DTE_BUCKETS: tuple[tuple[int, int | None, str], ...] = (
    (0, 7, "0-7"),
    (8, 30, "8-30"),
    (31, 60, "31-60"),
    (61, 90, "61-90"),
    (91, None, "90+"),
)
CLASSES = (
    "EXTREME_ITM", "VERY_DEEP_ITM", "DEEP_ITM", "ITM", "NEAR_ATM",
    "OTM", "DEEP_OTM", "VERY_DEEP_OTM", "EXTREME_OTM", "UNCLASSIFIED",
)  # fmt: skip


@dataclass(frozen=True)
class OtmConfig:
    atm_band: float = 0.01  # |K / S - 1| <= 1 % -> ATM by price
    near_atm: tuple[float, float] = (0.40, 0.60)
    otm_floor: float = 0.20  # 0.20-0.40 OTM
    deep_floor: float = 0.10  # 0.10-0.20 DEEP
    very_deep_floor: float = 0.05  # 0.05-0.10 VERY_DEEP, below EXTREME
    delta_check_tol: float = 0.10  # vendor vs Black-Scholes delta at our spot
    large_premium: float = 100_000.0  # USD day premium
    low_delta: float = 0.10
    surge_min_volume: float = 500.0
    surge_vol_oi: float = 2.0
    history_ratio: float = 3.0
    history_min_sessions: int = 3
    oi_change_ratio: float = 0.5
    oi_change_min: float = 500.0
    iv_jump_abs: float = 0.10
    iv_jump_rel: float = 0.25
    price_jump: float = 0.5
    cluster_min: int = 3
    consecutive_min_volume: float = 200.0
    multileg_tol: float = 0.02
    multileg_min_volume: float = 500.0
    multileg_width: float = 0.10  # legs within 10 % of the spot of each other
    max_spread_pct: float = 10.0
    min_open_interest: float = 100.0
    min_volume: float = 10.0
    min_tick_price: float = 0.05
    timestamp_mismatch_s: float = 900.0


DEFAULT_CONFIG = OtmConfig()


@dataclass(frozen=True)
class HistoryPoint:
    """One earlier session's end-of-snapshot values of one contract."""

    session: date
    volume: float | None
    open_interest: float | None
    iv: float | None


@dataclass
class OtmRow:
    symbol: str
    contract: str
    option_type: str
    strike: float
    expiration: date
    spot: float
    bid: float | None
    ask: float | None
    mid: float | None
    last: float | None
    prev_close: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None
    iv: float | None
    greeks_basis: str
    model_delta: float | None
    price_state: str
    otm_pct: float
    moneyness: float
    delta_class: str
    classification: str
    classification_confidence: str
    dte: int
    dte_bucket: str
    open_interest: float | None
    volume: float | None
    volume_oi: float | None
    multiplier: float
    unit_price: float | None
    unit_price_basis: str | None
    day_premium: float | None
    single_trade_premium: float | None
    risk: dict[str, Any]
    activity: str = "NORMAL"
    tags: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    not_evaluated: list[str] = field(default_factory=list)
    direction: str = "UNKNOWN"
    multi_leg_partners: list[str] = field(default_factory=list)
    data_source: str = ""
    data_timestamp: datetime | None = None
    quote_timestamp: datetime | None = None
    quality: str = "VALID"
    flags: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        for k in ("expiration", "data_timestamp", "quote_timestamp"):
            v = out[k]
            out[k] = v.isoformat() if v is not None else None
        return out


def _ok(v: float | None) -> bool:
    return v is not None and math.isfinite(v)


def ny_date(t: datetime) -> date:
    return t.astimezone(NEW_YORK).date()


def dte(expiry: date, now: datetime) -> int:
    return (expiry - ny_date(now)).days


def dte_bucket(days: int) -> str:
    for lo, hi, label in DTE_BUCKETS:
        if days >= lo and (hi is None or days <= hi):
            return label
    return "EXPIRED"


def price_state(is_call: bool, strike: float, spot: float, band: float) -> str:
    if abs(strike / spot - 1.0) <= band:
        return "ATM"
    itm = strike < spot if is_call else strike > spot
    return "ITM" if itm else "OTM"


def otm_pct(is_call: bool, strike: float, spot: float) -> float:
    raw = (strike - spot) / spot if is_call else (spot - strike) / spot
    return max(0.0, raw) * 100.0


def moneyness(is_call: bool, strike: float, spot: float) -> float:
    return spot / strike if is_call else strike / spot


def _band(x: float, cfg: OtmConfig, side: str) -> str:
    if x >= cfg.otm_floor:
        return side
    if x >= cfg.deep_floor:
        return f"DEEP_{side}"
    if x >= cfg.very_deep_floor:
        return f"VERY_DEEP_{side}"
    return f"EXTREME_{side}"


def delta_class(delta: float | None, state: str, cfg: OtmConfig = DEFAULT_CONFIG
                ) -> tuple[str, str, list[str]]:  # fmt: skip
    """(delta class, final classification, flags). The final class keeps the price state's
    side: an ITM contract is never classified OTM, whatever its delta says."""
    if not _ok(delta):
        return "DELTA_UNAVAILABLE", "UNCLASSIFIED", ["DELTA_UNAVAILABLE"]
    a = abs(float(delta))  # type: ignore[arg-type]
    lo, hi = cfg.near_atm
    if lo <= a <= hi:
        dc = "NEAR_ATM"
    elif a < lo:
        dc = _band(a, cfg, "OTM")
    else:
        dc = _band(1.0 - a, cfg, "ITM")
    flags: list[str] = []
    if state == "ATM":
        final = dc if dc == "NEAR_ATM" else "NEAR_ATM"
        if dc != "NEAR_ATM":
            flags.append("DELTA_DISAGREES_WITH_PRICE_STATE")
    elif state == "OTM":
        final = dc if dc.endswith("OTM") else "OTM"
        if not dc.endswith("OTM") and dc != "NEAR_ATM":
            flags.append("DELTA_DISAGREES_WITH_PRICE_STATE")
    else:  # ITM
        final = dc if dc.endswith("ITM") else "ITM"
        if not dc.endswith("ITM") and dc != "NEAR_ATM":
            flags.append("DELTA_DISAGREES_WITH_PRICE_STATE")
    return dc, final, flags


def adjusted_root(contract: str, underlying: str) -> bool:
    """OCC codes end in a 15-character date / right / strike suffix; a root with a digit or a
    non-letter (NVDA1, B1SPY) is an adjusted contract whose deliverable may not be 100 shares."""
    root = contract[:-15] if len(contract) > 15 else ""
    return bool(root) and not root.isalpha()


def _years(expiry: date, now: datetime) -> float:
    close = datetime(expiry.year, expiry.month, expiry.day, 16, 0, tzinfo=NEW_YORK)
    return (close.astimezone(UTC) - now).total_seconds() / (365.0 * 86400.0)


def _model_delta(c: OptionContract, spot: float, now: datetime, r: float, q: float
                 ) -> float | None:  # fmt: skip
    iv, t = c.implied_volatility, _years(c.expiration_date, now)
    if not _ok(iv) or not iv or t <= 0:
        return None
    try:
        return bs.greeks(c.is_call, spot, c.strike, t, r, q, float(iv)).delta
    except ValueError:
        return None


def _liquidity(
    c: OptionContract, spread_pct: float | None, cfg: OtmConfig
) -> tuple[str, list[str]]:
    reasons = []
    if c.open_interest is None or c.open_interest < cfg.min_open_interest:
        reasons.append("LOW_OPEN_INTEREST")
    if c.volume is None or c.volume < cfg.min_volume:
        reasons.append("LOW_VOLUME")
    if spread_pct is None:
        reasons.append("NO_TWO_SIDED_QUOTE")
    elif spread_pct > cfg.max_spread_pct:
        reasons.append("WIDE_SPREAD")
    level = "HIGH" if "NO_TWO_SIDED_QUOTE" in reasons or len(reasons) >= 2 else (
        "MEDIUM" if reasons else "LOW")  # fmt: skip
    return level, reasons


def classify(
    c: OptionContract,
    spot: float,
    now: datetime,
    *,
    r: float = 0.04,
    q: float = 0.0,
    multiplier: float | None = None,
    prev_close: float | None = None,
    cfg: OtmConfig = DEFAULT_CONFIG,
) -> OtmRow | None:
    """One contract's row, or None when it has expired (DTE < 0)."""
    days = dte(c.expiration_date, now)
    if days < 0:
        return None
    flags: list[str] = list(c.quality_flags)
    is_call = c.is_call
    state = price_state(is_call, c.strike, spot, cfg.atm_band)
    model = _model_delta(c, spot, now, r, q)
    delta = c.delta if _ok(c.delta) else None
    basis = c.greeks_basis.value
    if delta is None and model is not None:  # IV present, vendor gave no delta: BS from the IV
        delta, basis = model, Basis.MODEL_COMPUTED.value
        flags.append("DELTA_MODEL_COMPUTED")
    elif delta is not None and model is not None and abs(delta - model) > cfg.delta_check_tol:
        flags.append("VENDOR_DELTA_INCONSISTENT_WITH_SPOT")
    dc, final, dflags = delta_class(delta, state, cfg)
    flags += dflags
    if not _ok(c.implied_volatility) or not c.implied_volatility:
        flags.append("IV_UNAVAILABLE")
    if days == 0:
        flags.append("ZERO_DTE")
        if delta is not None:
            flags.append("DELTA_UNSTABLE_NEAR_EXPIRY")
    if c.open_interest == 0:
        flags.append("ZERO_OPEN_INTEREST")
    if c.volume == 0 or c.volume is None:
        flags.append("NO_VOLUME_TODAY")
    crossed = _ok(c.bid) and _ok(c.ask) and (c.ask or 0) < (c.bid or 0)
    if crossed:
        flags.append("CROSSED_QUOTE")
    mid = None if crossed else c.mid
    if mid is not None:
        unit, unit_basis = mid, "MID"
    elif _ok(c.last) and c.last:
        unit, unit_basis = c.last, "LAST_TRADE"
        flags.append("PRICE_FROM_LAST_TRADE")
    else:
        unit, unit_basis = None, None
        flags.append("NO_PRICE")
    if unit is not None and unit < cfg.min_tick_price:
        flags.append("MIN_TICK_PRICE")
    if multiplier is None:
        multiplier = DEFAULT_MULTIPLIER
        if adjusted_root(c.contract_symbol, c.underlying_symbol):
            flags.append("ADJUSTED_CONTRACT_MULTIPLIER_UNVERIFIED")
    elif multiplier != DEFAULT_MULTIPLIER:
        flags.append("NON_STANDARD_MULTIPLIER")
    trade_px = c.last if _ok(c.last) and c.last else None
    if c.volume and trade_px is not None:
        day_premium: float | None = c.volume * trade_px * multiplier
        flags.append("DAY_PREMIUM_FROM_LAST_PRICE")
    elif c.volume and mid is not None:
        day_premium = c.volume * mid * multiplier
        flags.append("DAY_PREMIUM_FROM_MID")
    else:
        day_premium = 0.0 if c.volume == 0 else None
    flags.append("TRADE_LEVEL_DATA_UNAVAILABLE")
    spread_pct = (
        ((c.ask or 0.0) - (c.bid or 0.0)) / mid * 100.0 if mid and c.bid and c.bid > 0 else None
    )
    liq, liq_reasons = _liquidity(c, spread_pct, cfg)
    pct = otm_pct(is_call, c.strike, spot)
    be = None if unit is None else (c.strike + unit if is_call else c.strike - unit)
    risk = {
        "side": "BUYER",
        "max_loss_per_contract": None if unit is None else round(unit * multiplier, 4),
        "breakeven": None if be is None else round(be, 4),
        "breakeven_distance_pct": None if be is None else round((be / spot - 1.0) * 100.0, 4),
        "move_to_itm_pct": round(((c.strike / spot) - 1.0) * 100.0, 4) if state == "OTM" else 0.0,
        "spread_pct": None if spread_pct is None else round(spread_pct, 4),
        "liquidity_risk": liq,
        "liquidity_reasons": liq_reasons,
        "delta": delta,
        "iv": c.implied_volatility,
        "dte": days,
        "note": "Delta is not the probability of profit; a buyer can lose the whole premium.",
    }
    flags.append("DELTA_IS_NOT_PROBABILITY")
    confidence = "LOW"
    if delta is not None:
        good = (
            basis == Basis.VENDOR.value
            and "VENDOR_DELTA_INCONSISTENT_WITH_SPOT" not in flags
            and "DELTA_DISAGREES_WITH_PRICE_STATE" not in flags
            and mid is not None and days > 0 and (c.open_interest or 0) > 0
        )  # fmt: skip
        confidence = "HIGH" if good else "MEDIUM"
        if "DELTA_DISAGREES_WITH_PRICE_STATE" in flags or days == 0:
            confidence = "LOW"
    quality = Quality.INVALID.value if crossed else c.data_quality_status.value
    return OtmRow(
        symbol=c.underlying_symbol, contract=c.contract_symbol, option_type=c.option_type,
        strike=c.strike, expiration=c.expiration_date, spot=spot, bid=c.bid, ask=c.ask, mid=mid,
        last=c.last, prev_close=prev_close, delta=delta, gamma=c.gamma, theta=c.theta,
        vega=c.vega, iv=c.implied_volatility, greeks_basis=basis, model_delta=model,
        price_state=state, otm_pct=round(pct, 4), moneyness=round(moneyness(is_call, c.strike,
        spot), 6), delta_class=dc, classification=final, classification_confidence=confidence,
        dte=days, dte_bucket=dte_bucket(days), open_interest=c.open_interest, volume=c.volume,
        volume_oi=(c.volume / c.open_interest if c.volume is not None and c.open_interest
                   else None),
        multiplier=multiplier, unit_price=unit, unit_price_basis=unit_basis,
        day_premium=None if day_premium is None else round(day_premium, 2),
        single_trade_premium=None, risk=risk, data_source=c.provider,
        data_timestamp=c.trade_timestamp, quote_timestamp=c.source_timestamp, quality=quality,
        flags=list(dict.fromkeys(flags)),
    )  # fmt: skip


def _deep(row: OtmRow) -> bool:
    return row.classification in ("DEEP_OTM", "VERY_DEEP_OTM", "EXTREME_OTM")


def scan(
    rows: Sequence[OtmRow],
    history: Sequence[Mapping[str, HistoryPoint]] = (),
    cfg: OtmConfig = DEFAULT_CONFIG,
    aggressor: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Scanner signals on the rows (in place) and the cross-contract findings.

    `history` = earlier sessions' points by contract, newest first, all strictly before the
    rows' session (the caller guarantees point in time)."""
    evaluated = [r for r in rows if r.quality != Quality.INVALID.value]
    has_history = len(history) > 0
    for r in evaluated:
        v, oi = r.volume or 0.0, r.open_interest
        if r.delta is not None and abs(r.delta) < cfg.low_delta and r.price_state == "OTM" and (
            r.day_premium or 0.0) >= cfg.large_premium:  # fmt: skip
            r.signals.append("LOW_DELTA_LARGE_CALL" if r.option_type == "CALL"
                             else "LOW_DELTA_LARGE_PUT")  # fmt: skip
        if r.price_state == "OTM" and v >= cfg.surge_min_volume and (
            (oi and v / oi >= cfg.surge_vol_oi) or oi == 0):  # fmt: skip
            r.signals.append("OTM_VOLUME_SURGE")
        if _deep(r) and r.prev_close and r.unit_price and r.unit_price >= (
            1 + cfg.price_jump) * r.prev_close and oi and v / oi >= 1.0:  # fmt: skip
            r.signals.append("PRICE_AND_VOLUME_SPIKE")
        if not has_history:
            r.not_evaluated += ["VOLUME_ABOVE_HISTORY", "OI_CHANGE", "IV_JUMP"]
            continue
        past = [h[r.contract] for h in history if r.contract in h]
        vols = [p.volume for p in past if p.volume is not None]
        if len(vols) >= cfg.history_min_sessions:
            mean = sum(vols) / len(vols)
            if v >= cfg.surge_min_volume and v >= cfg.history_ratio * max(mean, 1.0):
                r.signals.append("VOLUME_ABOVE_HISTORY")
        else:
            r.not_evaluated.append("VOLUME_ABOVE_HISTORY")
        prev = past[0] if past else None
        if prev is None:
            r.not_evaluated += ["OI_CHANGE", "IV_JUMP"]
            continue
        if prev.open_interest is not None and oi is not None:
            d_oi = oi - prev.open_interest
            if abs(d_oi) >= cfg.oi_change_min and abs(d_oi) >= cfg.oi_change_ratio * max(
                prev.open_interest, 1.0):  # fmt: skip
                r.signals.append("OI_CHANGE")
        else:
            r.not_evaluated.append("OI_CHANGE")
        if prev.iv and r.iv:
            if r.iv - prev.iv >= cfg.iv_jump_abs or r.iv >= (1 + cfg.iv_jump_rel) * prev.iv:
                r.signals.append("IV_JUMP")
        else:
            r.not_evaluated.append("IV_JUMP")
    clusters: list[dict[str, Any]] = []
    for typ in ("CALL", "PUT"):
        surge = [r for r in evaluated if r.option_type == typ and "OTM_VOLUME_SURGE" in r.signals]
        strikes = sorted({r.strike for r in surge})
        if len(strikes) >= cfg.cluster_min:
            clusters.append({"kind": "STRIKE_CLUSTER", "type": typ, "strikes": strikes,
                             "contracts": [r.contract for r in surge]})  # fmt: skip
            for r in surge:
                r.signals.append("STRIKE_CLUSTER")
    by_exp: dict[tuple[date, str], list[OtmRow]] = {}
    for r in rows:
        by_exp.setdefault((r.expiration, r.option_type), []).append(r)
    for (exp, typ), group in sorted(by_exp.items()):
        group.sort(key=lambda x: x.strike)
        run: list[OtmRow] = []
        for cur in [*group, None]:
            if cur is not None and _active(cur, cfg):
                run.append(cur)
                continue
            if len(run) >= cfg.cluster_min:
                clusters.append({"kind": "CONSECUTIVE_STRIKES", "type": typ,
                                 "expiration": exp.isoformat(),
                                 "strikes": [x.strike for x in run],
                                 "contracts": [x.contract for x in run]})  # fmt: skip
                for x in run:
                    x.signals.append("CONSECUTIVE_STRIKES")
            run = []
    _multi_leg(rows, cfg)
    for r in rows:
        r.signals = list(dict.fromkeys(r.signals))
        r.not_evaluated = list(dict.fromkeys(r.not_evaluated))
        if (r.day_premium or 0.0) >= cfg.large_premium:
            r.activity = "LARGE"
        elif r.signals:
            r.activity = "UNUSUAL"
        side = (aggressor or {}).get(r.contract)
        if side in ("BUY", "SELL") and "POSSIBLE_MULTI_LEG" not in r.tags:
            r.direction = side
        else:
            r.direction = "UNKNOWN"
            if "POSSIBLE_MULTI_LEG" in r.tags:
                r.flags.append("MULTI_LEG_DIRECTION_UNCONFIRMED")
            r.flags.append("FLOW_DIRECTION_UNKNOWN")
        r.flags = list(dict.fromkeys(r.flags))
    return {
        "clusters": clusters,
        "history_sessions": len(history),
        "history_rules": "EVALUATED" if has_history else "NOT_EVALUATED_NO_HISTORY",
    }


def _active(r: OtmRow, cfg: OtmConfig) -> bool:
    """An OTM strike that traded at least its open interest (and a minimum volume) today."""
    v, oi = r.volume or 0.0, r.open_interest
    return (
        r.quality != Quality.INVALID.value and r.price_state == "OTM"
        and v >= cfg.consecutive_min_volume and oi is not None and (oi == 0 or v >= oi)
    )  # fmt: skip


def _related(a: OtmRow, b: OtmRow, cfg: OtmConfig) -> bool:
    """A plausible two-leg structure: a vertical (same type, strikes within multileg_width of
    the spot) or a straddle / strangle (call and put, strikes within multileg_width)."""
    return abs(a.strike - b.strike) <= cfg.multileg_width * a.spot


def _multi_leg(rows: Sequence[OtmRow], cfg: OtmConfig) -> None:
    """Same expiry, near-identical volume (within multileg_tol) on two structurally related
    contracts: a spread or a straddle / strangle is possible. Each contract is compared with
    the next MULTILEG_WINDOW contracts in volume order (O(n log n))."""
    by_exp: dict[date, list[OtmRow]] = {}
    for r in rows:
        if (r.volume or 0) >= cfg.multileg_min_volume and r.quality != Quality.INVALID.value:
            by_exp.setdefault(r.expiration, []).append(r)
    for group in by_exp.values():
        group.sort(key=lambda x: x.volume or 0.0)
        for i, a in enumerate(group):
            for b in group[i + 1 : i + 1 + MULTILEG_WINDOW]:
                va, vb = a.volume or 0.0, b.volume or 0.0
                if not vb or abs(vb - va) / vb > cfg.multileg_tol:
                    break
                if not _related(a, b, cfg):
                    continue
                for x, y in ((a, b), (b, a)):
                    if "POSSIBLE_MULTI_LEG" not in x.tags:
                        x.tags.append("POSSIBLE_MULTI_LEG")
                    if len(x.multi_leg_partners) < 5:
                        x.multi_leg_partners.append(y.contract)


def timestamp_flags(spot_at: datetime | None, newest_trade: datetime | None,
                    cfg: OtmConfig = DEFAULT_CONFIG) -> list[str]:  # fmt: skip
    """Spot and option data from different times: an option trade newer than the spot, or the
    option data from an earlier New York session than the spot (volumes, OI and the vendor's
    Greeks then describe the previous session while OTM% uses today's price)."""
    if spot_at is None:
        return ["SPOT_TIME_UNKNOWN"]
    if newest_trade is None:
        return ["OPTION_TRADE_TIME_UNKNOWN"]
    out = []
    if (newest_trade - spot_at).total_seconds() > cfg.timestamp_mismatch_s:
        out.append("SOURCE_TIMESTAMP_MISMATCH")
    if ny_date(newest_trade) < ny_date(spot_at):
        out += ["SOURCE_TIMESTAMP_MISMATCH", "OPTION_DATA_FROM_EARLIER_SESSION"]
    return list(dict.fromkeys(out))


SORT_KEYS = {"premium": "day_premium", "delta": "delta", "volume": "volume", "otm": "otm_pct",
             "iv": "iv", "dte": "dte", "vol_oi": "volume_oi"}  # fmt: skip


@dataclass(frozen=True)
class OtmFilter:
    option_type: str | None = None  # CALL / PUT
    classes: tuple[str, ...] = ()
    delta_min: float | None = None  # on |delta|
    delta_max: float | None = None
    dte_min: int | None = None
    dte_max: int | None = None
    iv_min: float | None = None
    iv_max: float | None = None
    min_premium: float | None = None
    min_vol_oi: float | None = None
    signals_only: bool = False


def _between(v: float | None, lo: float | None, hi: float | None) -> bool:
    if lo is None and hi is None:
        return True
    if v is None:
        return False
    return (lo is None or v >= lo) and (hi is None or v <= hi)


def keep(r: OtmRow, f: OtmFilter) -> bool:
    if f.option_type and r.option_type != f.option_type:
        return False
    if f.classes and r.classification not in f.classes:
        return False
    if not _between(None if r.delta is None else abs(r.delta), f.delta_min, f.delta_max):
        return False
    if not _between(r.dte, f.dte_min, f.dte_max) or not _between(r.iv, f.iv_min, f.iv_max):
        return False
    if f.min_premium is not None and (r.day_premium or 0.0) < f.min_premium:
        return False
    if f.min_vol_oi is not None and (r.volume_oi is None or r.volume_oi < f.min_vol_oi):
        return False
    return not (f.signals_only and not r.signals)


def order(rows: Sequence[OtmRow], sort: str = "premium", descending: bool = True
          ) -> list[OtmRow]:  # fmt: skip
    attr = SORT_KEYS.get(sort, "day_premium")

    def key(r: OtmRow) -> tuple[int, float]:
        v = getattr(r, attr)
        if v is None:
            return (1, 0.0)
        x = abs(float(v)) if attr == "delta" else float(v)
        return (0, -x if descending else x)

    return sorted(rows, key=key)


__all__ = [
    "CLASSES",
    "DEFAULT_CONFIG",
    "DEFAULT_MULTIPLIER",
    "DTE_BUCKETS",
    "SORT_KEYS",
    "VERSION",
    "HistoryPoint",
    "OtmConfig",
    "OtmFilter",
    "OtmRow",
    "adjusted_root",
    "classify",
    "delta_class",
    "dte",
    "dte_bucket",
    "keep",
    "moneyness",
    "ny_date",
    "order",
    "otm_pct",
    "price_state",
    "scan",
    "timestamp_flags",
]
