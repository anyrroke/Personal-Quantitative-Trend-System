"""Unified option observation model, provider field mapping and data-quality validation.

Every provider's rows are mapped into `OptionContract` through an explicit FIELD_MAP entry that
states the provider field, the unit and the basis (VENDOR / MODEL_COMPUTED / NOT_PROVIDED).
Fields whose meaning differs between providers are never merged silently: e.g. a vendor's
"smoothed" IV is recorded as such (iv_basis) and Greeks we compute ourselves from an IV are
labelled MODEL_COMPUTED. Units: prices in the contract currency per share, IV as a decimal
per year, theta per calendar day, vega / rho per 1 point, volume / OI in contracts."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from enum import StrEnum

from pqp.options_intel import bs

MIN_IV = 0.01  # below 1 % per year an IV is treated as a placeholder, not a value


class Quality(StrEnum):
    VALID = "VALID"
    PARTIAL_DATA = "PARTIAL_DATA"  # usable with gaps (e.g. no bid / ask, no OI)
    STALE_DATA = "STALE_DATA"  # older than the freshness limit
    INVALID = "INVALID"  # crossed / negative / impossible values - excluded from metrics


class Basis(StrEnum):
    VENDOR = "VENDOR"  # delivered by the provider
    MODEL_COMPUTED = "MODEL_COMPUTED"  # computed here (Black-Scholes from the IV)
    NOT_PROVIDED = "NOT_PROVIDED"


@dataclass(frozen=True)
class FieldSpec:
    provider_field: str | None
    unit: str
    basis: Basis
    note: str = ""


# provider -> standard field -> spec (documentation + mapping; used by the normalizers and
# rendered in the field-mapping report)
FIELD_MAP: Mapping[str, Mapping[str, FieldSpec]] = {
    "yahoo_market": {
        "bid": FieldSpec("bid", "USD/share", Basis.VENDOR),
        "ask": FieldSpec("ask", "USD/share", Basis.VENDOR),
        "last": FieldSpec("lastPrice", "USD/share", Basis.VENDOR),
        "volume": FieldSpec("volume", "contracts (session)", Basis.VENDOR),
        "open_interest": FieldSpec("openInterest", "contracts", Basis.VENDOR),
        "implied_volatility": FieldSpec(
            "impliedVolatility", "decimal/yr", Basis.VENDOR, "Yahoo's own IV; method not documented"
        ),
        "greeks": FieldSpec(None, "-", Basis.MODEL_COMPUTED, "BSM from the vendor IV"),
        "trade_timestamp": FieldSpec("lastTradeDate", "UTC", Basis.VENDOR),
        "aggressor_side": FieldSpec(None, "-", Basis.NOT_PROVIDED),
    },
    "longbridge": {
        "bid": FieldSpec(None, "-", Basis.NOT_PROVIDED, "option_quote has no bid / ask"),
        "ask": FieldSpec(None, "-", Basis.NOT_PROVIDED),
        "last": FieldSpec("last_done", "USD/share", Basis.VENDOR),
        "volume": FieldSpec("volume", "contracts (session)", Basis.VENDOR),
        "open_interest": FieldSpec("open_interest", "contracts", Basis.VENDOR),
        "implied_volatility": FieldSpec("implied_volatility", "decimal/yr", Basis.VENDOR),
        "greeks": FieldSpec(None, "-", Basis.MODEL_COMPUTED, "SDK option_quote has no Greeks"),
        "trade_timestamp": FieldSpec("timestamp", "UTC", Basis.VENDOR),
        "aggressor_side": FieldSpec(None, "-", Basis.NOT_PROVIDED),
    },
    "orats": {
        "bid": FieldSpec("callBidPrice / putBidPrice", "USD/share", Basis.VENDOR),
        "ask": FieldSpec("callAskPrice / putAskPrice", "USD/share", Basis.VENDOR),
        "last": FieldSpec(None, "-", Basis.NOT_PROVIDED, "strikes carry value, not last"),
        "volume": FieldSpec("callVolume / putVolume", "contracts", Basis.VENDOR),
        "open_interest": FieldSpec("callOpenInterest / putOpenInterest", "contracts", Basis.VENDOR),
        "implied_volatility": FieldSpec(
            "callMidIv / putMidIv",
            "decimal/yr",
            Basis.VENDOR,
            "mid IV; smvVol (smoothed) kept separately",
        ),
        "greeks": FieldSpec(
            "delta, gamma, theta, vega, rho",
            "ORATS units (call delta; per docs)",
            Basis.VENDOR,
            "one delta per strike (call)",
        ),
        "trade_timestamp": FieldSpec("updatedAt", "UTC", Basis.VENDOR),
        "aggressor_side": FieldSpec(
            "aggressorSide (time & sales only)", "BUY/SELL/blank", Basis.VENDOR
        ),
    },
}


@dataclass(frozen=True)
class OptionContract:
    underlying_symbol: str
    contract_symbol: str
    expiration_date: date
    strike: float
    option_type: str  # CALL / PUT
    provider: str
    source_timestamp: datetime | None  # vendor event / snapshot time (None = unknown)
    ingestion_timestamp: datetime
    bid: float | None = None
    ask: float | None = None
    last: float | None = None
    volume: float | None = None
    open_interest: float | None = None
    implied_volatility: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    rho: float | None = None
    underlying_price: float | None = None
    trade_timestamp: datetime | None = None
    aggressor_side: str | None = None  # BUY / SELL / None (unknown)
    trade_condition: str | None = None
    iv_basis: Basis = Basis.VENDOR
    greeks_basis: Basis = Basis.NOT_PROVIDED
    data_quality_status: Quality = Quality.VALID
    quality_flags: tuple[str, ...] = ()

    @property
    def is_call(self) -> bool:
        return self.option_type == "CALL"

    @property
    def data_delay_seconds(self) -> float | None:
        if self.source_timestamp is None:
            return None
        return (self.ingestion_timestamp - self.source_timestamp).total_seconds()

    @property
    def mid(self) -> float | None:
        if self.bid is None or self.ask is None or self.bid <= 0 or self.ask < self.bid:
            return None
        return 0.5 * (self.bid + self.ask)


@dataclass(frozen=True)
class ChainSnapshot:
    """All contracts of one underlying from one provider at one time (several expiries)."""

    underlying_symbol: str
    provider: str
    as_of: datetime  # ingestion time
    underlying_price: float | None
    underlying_price_source: str  # e.g. "yahoo_market quote" - never a vendor reference price
    contracts: tuple[OptionContract, ...]
    flags: tuple[str, ...] = ()
    expirations_available: tuple[date, ...] = field(default=())

    @property
    def usable(self) -> tuple[OptionContract, ...]:
        return tuple(c for c in self.contracts if c.data_quality_status is not Quality.INVALID)


def _num(v: float | None) -> bool:
    return v is not None and math.isfinite(v)


def validate(c: OptionContract, now: datetime, max_age_s: float = 3 * 86400) -> OptionContract:
    """Quality status + flags. INVALID rows stay recorded but are excluded from metrics."""
    flags: list[str] = list(c.quality_flags)
    invalid = False
    for name in ("bid", "ask", "last", "volume", "open_interest", "implied_volatility"):
        v = getattr(c, name)
        if v is not None and (not math.isfinite(v) or v < 0):
            flags.append(f"NEGATIVE_OR_NON_FINITE_{name.upper()}")
            invalid = True
    if c.strike <= 0:
        flags.append("NON_POSITIVE_STRIKE")
        invalid = True
    if _num(c.bid) and _num(c.ask) and c.ask is not None and c.bid is not None and c.ask < c.bid:
        flags.append("CROSSED_QUOTE")
        invalid = True
    iv = c.implied_volatility
    if iv is not None and 0 <= iv < MIN_IV:  # vendor placeholder (e.g. 1e-5 without a quote)
        flags.append("IMPLAUSIBLE_IV_LOW")
        c = replace(c, implied_volatility=None)
    if c.implied_volatility is not None and c.implied_volatility > 5.0:
        flags.append("IMPLAUSIBLE_IV")  # > 500 % per year
        invalid = True
    partial = False
    if not (_num(c.bid) and c.bid and c.bid > 0) or not _num(c.ask):
        flags.append("NO_TWO_SIDED_QUOTE")
        partial = True
    if c.open_interest is None:
        flags.append("NO_OPEN_INTEREST")
        partial = True
    if not _num(c.implied_volatility) or not c.implied_volatility:
        flags.append("NO_IV")
        partial = True
    stale = (
        c.source_timestamp is not None and (now - c.source_timestamp).total_seconds() > max_age_s
    )
    if stale:
        flags.append("STALE_DATA")
    status = (
        Quality.INVALID
        if invalid
        else Quality.STALE_DATA
        if stale
        else Quality.PARTIAL_DATA
        if partial
        else Quality.VALID
    )
    return replace(c, data_quality_status=status, quality_flags=tuple(dict.fromkeys(flags)))


def year_fraction(expiry: date, now: datetime) -> float:
    """ACT/365 to 16:00 New York on expiry, approximated as 21:00 UTC (stated assumption)."""
    exp = datetime(expiry.year, expiry.month, expiry.day, 21, 0, tzinfo=UTC)
    return max((exp - now).total_seconds(), 0.0) / (365.0 * 86400.0)


def with_model_greeks(
    c: OptionContract, spot: float, now: datetime, r: float, q: float = 0.0
) -> OptionContract:
    """Fill Greeks from the contract's IV when the vendor gave none (labelled MODEL_COMPUTED)."""
    if c.greeks_basis is Basis.VENDOR or not _num(c.implied_volatility) or not c.implied_volatility:
        return c
    t = year_fraction(c.expiration_date, now)
    if t <= 0 or spot <= 0:
        return c
    g = bs.greeks(c.is_call, spot, c.strike, t, r, q, float(c.implied_volatility))
    return replace(
        c,
        delta=g.delta,
        gamma=g.gamma,
        theta=g.theta,
        vega=g.vega,
        rho=g.rho,
        greeks_basis=Basis.MODEL_COMPUTED,
    )


def merge_conflicts(
    a: Sequence[OptionContract],
    b: Sequence[OptionContract],
    iv_tol: float = 0.02,
    oi_tol: float = 0.05,
) -> list[dict[str, object]]:
    """Cross-provider comparison of the same contracts (by expiry / strike / type): differences
    are REPORTED, values are never averaged or overwritten."""
    index = {(c.expiration_date, c.strike, c.option_type): c for c in b}
    out: list[dict[str, object]] = []
    for c in a:
        o = index.get((c.expiration_date, c.strike, c.option_type))
        if o is None:
            continue
        for name, tol, rel in (
            ("implied_volatility", iv_tol, False),
            ("open_interest", oi_tol, True),
        ):
            x, y = getattr(c, name), getattr(o, name)
            if x is None or y is None:
                continue
            diff = abs(x - y) / max(abs(y), 1e-12) if rel else abs(x - y)
            if diff > tol:
                out.append(
                    {
                        "expiry": c.expiration_date.isoformat(),
                        "strike": c.strike,
                        "type": c.option_type,
                        "field": name,
                        c.provider: x,
                        o.provider: y,
                        "difference": round(diff, 6),
                    }
                )
    return out
