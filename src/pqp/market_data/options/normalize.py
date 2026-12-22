"""Provider rows -> unified OptionContract / ChainSnapshot / OptionTrade (FIELD_MAP in
pqp.options_intel.contracts documents every mapping). Duck-typed: no vendor module is imported
(architecture rule). The underlying price always comes from the CALLER's stock quote; a
vendor's reference price (ORATS stockPrice) is kept only as a cross-check flag."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pqp.options_intel.contracts import (
    Basis,
    ChainSnapshot,
    OptionContract,
    validate,
    with_model_greeks,
)
from pqp.options_intel.positioning import OptionTrade

STALE_CHAIN_S = 3 * 86400


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _date(v: Any) -> date | None:
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _ts(v: Any) -> datetime | None:
    if isinstance(v, datetime):
        return v.astimezone(UTC) if v.tzinfo else None
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(UTC) if t.tzinfo else None


def _finish(contracts: Iterable[OptionContract], spot: float | None, now: datetime, r: float
            ) -> tuple[OptionContract, ...]:  # fmt: skip
    out = []
    for c in contracts:
        c = validate(c, now)
        out.append(with_model_greeks(c, spot, now, r) if spot else c)
    return tuple(out)


def from_yahoo(
    chains: Sequence[Any], *, spot: float | None, spot_source: str, now: datetime, r: float
) -> ChainSnapshot:
    """Yahoo OptionChain objects (providers.yahoo): IV is Yahoo's own; Greeks MODEL_COMPUTED;
    the snapshot time of a contract is its last trade time (Yahoo gives no quote time)."""
    contracts = []
    underlying = chains[0].underlying if chains else ""
    exps: set[date] = set()
    for ch in chains:
        exps |= {d for d in (_date(e) for e in getattr(ch, "expirations_available", ())) if d}
        for q in ch.contracts:
            last_trade = _ts(q.last_trade_at)
            contracts.append(
                OptionContract(
                    underlying_symbol=underlying,
                    contract_symbol=str(q.contract),
                    expiration_date=q.expiry,
                    strike=_f(q.strike) or 0.0,
                    option_type=q.right,
                    provider=getattr(ch, "source", "yahoo_market"),
                    source_timestamp=None,
                    ingestion_timestamp=now,
                    bid=_f(q.bid),
                    ask=_f(q.ask),
                    last=_f(q.last),
                    volume=_f(q.volume),
                    open_interest=_f(q.open_interest),
                    implied_volatility=_f(q.implied_volatility),
                    underlying_price=spot,
                    trade_timestamp=last_trade,
                    iv_basis=Basis.VENDOR,
                    quality_flags=("FEED_UNKNOWN", "UNOFFICIAL_SOURCE", "QUOTE_TIME_UNKNOWN"),
                )
            )
    flags = ["UNOFFICIAL_SOURCE", "FEED_UNKNOWN", "NO_TRADE_LEVEL_DATA", "QUOTE_TIME_UNKNOWN"]
    # Yahoo gives no quote time: the chain is STALE when even its newest trade is old
    newest = max((c.trade_timestamp for c in contracts if c.trade_timestamp), default=None)
    if newest is None or (now - newest).total_seconds() > STALE_CHAIN_S:
        flags.append("STALE_DATA")
        contracts = [
            replace(c, source_timestamp=newest or now - timedelta(seconds=STALE_CHAIN_S + 1))
            for c in contracts
        ]
    return ChainSnapshot(underlying, "yahoo_market", now, spot, spot_source,
                         _finish(contracts, spot, now, r), tuple(flags),
                         tuple(sorted(exps)))  # fmt: skip


def from_orats_strikes(
    rows: Sequence[dict[str, Any]], *, spot: float | None, spot_source: str, now: datetime, r: float
) -> ChainSnapshot:
    """ORATS /strikes rows: one row = one strike with call AND put fields. Call Greeks are the
    vendor's (delta is the call delta per the docs); put Greeks are MODEL_COMPUTED from putMidIv
    (not derived by assumption from the call delta)."""
    contracts = []
    underlying = str(rows[0].get("ticker", "")) if rows else ""
    ref_prices = {x for r_ in rows if (x := _f(r_.get("stockPrice"))) is not None}
    for row in rows:
        e, k = _date(row.get("expirDate")), _f(row.get("strike"))
        if e is None or k is None:
            continue
        upd = _ts(row.get("updatedAt"))
        for call in (True, False):
            p = "call" if call else "put"
            c = OptionContract(
                underlying_symbol=underlying, contract_symbol=f"{underlying} {e} {k:g} "
                                                              f"{'C' if call else 'P'}",
                expiration_date=e, strike=k, option_type="CALL" if call else "PUT",
                provider="orats", source_timestamp=upd, ingestion_timestamp=now,
                bid=_f(row.get(f"{p}BidPrice")), ask=_f(row.get(f"{p}AskPrice")),
                volume=_f(row.get(f"{p}Volume")), open_interest=_f(row.get(f"{p}OpenInterest")),
                implied_volatility=_f(row.get(f"{p}MidIv")), underlying_price=spot,
                iv_basis=Basis.VENDOR)  # fmt: skip
            if call and _f(row.get("delta")) is not None:
                c = OptionContract(
                    **{
                        **c.__dict__,
                        "delta": _f(row.get("delta")),
                        "gamma": _f(row.get("gamma")),
                        "theta": _f(row.get("theta")),
                        "vega": _f(row.get("vega")),
                        "rho": _f(row.get("rho")),
                        "greeks_basis": Basis.VENDOR,
                    }
                )
            contracts.append(c)
    flags = ["VENDOR_REFERENCE_PRICE_NOT_USED"] if ref_prices else []
    if spot is not None and ref_prices and min(abs(x - spot) / spot for x in ref_prices) > 0.01:
        flags.append("VENDOR_REFERENCE_PRICE_DIFFERS_FROM_QUOTE")
    return ChainSnapshot(
        underlying, "orats", now, spot, spot_source, _finish(contracts, spot, now, r), tuple(flags)
    )


def from_longbridge(
    quotes: Sequence[dict[str, Any]],
    *,
    underlying: str,
    spot: float | None,
    spot_source: str,
    now: datetime,
    r: float,
) -> ChainSnapshot:
    """Longbridge option_quote rows (OPTION_QUOTE_FIELDS). No bid / ask in the SDK; IV unit not
    verified live - an implausible value fails validation (INVALID) instead of being rescaled."""
    contracts = []
    for q in quotes:
        e, k = _date(q.get("expiry_date")), _f(q.get("strike_price"))
        side = str(q.get("direction") or "").lower()
        if e is None or k is None or ("call" not in side and "put" not in side):
            continue
        ts = _ts(q.get("timestamp"))
        contracts.append(OptionContract(
            underlying_symbol=underlying, contract_symbol=str(q.get("symbol")),
            expiration_date=e, strike=k, option_type="CALL" if "call" in side else "PUT",
            provider="longbridge", source_timestamp=ts, ingestion_timestamp=now,
            last=_f(q.get("last_done")), volume=_f(q.get("volume")),
            open_interest=_f(q.get("open_interest")),
            implied_volatility=_f(q.get("implied_volatility")), underlying_price=spot,
            trade_timestamp=ts, iv_basis=Basis.VENDOR,
            quality_flags=("NO_BID_ASK_IN_SDK", "IV_UNIT_UNVERIFIED_LIVE")))  # fmt: skip
    return ChainSnapshot(
        underlying,
        "longbridge",
        now,
        spot,
        spot_source,
        _finish(contracts, spot, now, r),
        ("NO_BID_ASK_IN_SDK",),
    )


def trades_from_orats(rows: Sequence[dict[str, Any]]) -> list[OptionTrade]:
    """ORATS time & sales rows -> OptionTrade. aggressorSide blank -> None (unknown)."""
    out = []
    for r in rows:
        e, k, price, size = (
            _date(r.get("expirDate")),
            _f(r.get("strike")),
            _f(r.get("price")),
            _f(r.get("size")),
        )
        ts = _ts(r.get("eventTime"))
        cp = str(r.get("callPut") or "").upper()
        if None in (e, k, price, size) or ts is None or cp not in ("C", "P", "CALL", "PUT"):
            continue
        side = str(r.get("aggressorSide") or "").upper()
        out.append(OptionTrade(
            contract_symbol=str(r.get("symbol") or ""), option_type="CALL" if cp[0] == "C"
            else "PUT", strike=float(k or 0), expiration_date=e or date.min,
            price=float(price or 0), size=float(size or 0), timestamp=ts,
            aggressor_side=side if side in ("BUY", "SELL") else None,
            bid=_f(r.get("bidPrice")), ask=_f(r.get("askPrice")),
            condition=str(r.get("exchangeSaleConditions") or "") or None,
            provider="orats"))  # fmt: skip
    return out


def from_cboe(chain: Any, *, now: datetime) -> ChainSnapshot:
    """A Cboe FullChain (providers.cboe, free delayed feed): IV and Greeks are Cboe's own
    (VENDOR); the snapshot time is the document timestamp; the spot is the same document's
    `current_price`. No trade aggressor side, no time & sales."""
    spot = _f(chain.underlying_price)
    snap_at = chain.underlying_at
    contracts = []
    for q in chain.contracts:
        greeks = {name: _f(getattr(q, name)) for name in ("delta", "gamma", "theta", "vega", "rho")}
        has_greeks = greeks["delta"] is not None
        bid, ask = _f(q.bid), _f(q.ask)
        extra: tuple[str, ...] = ()
        if ask == 0 and bid:  # Cboe sends ask 0 for "no offer": a one-sided quote, not crossed
            ask, extra = None, ("NO_ASK",)
        contracts.append(
            OptionContract(
                underlying_symbol=chain.underlying.lstrip("_^"),
                contract_symbol=str(q.contract),
                expiration_date=q.expiry,
                strike=_f(q.strike) or 0.0,
                option_type=q.right,
                provider="cboe",
                source_timestamp=snap_at,
                ingestion_timestamp=now,
                bid=bid,
                ask=ask,
                last=_f(q.last),
                volume=_f(q.volume),
                open_interest=_f(q.open_interest),
                implied_volatility=_f(q.implied_volatility),
                underlying_price=spot,
                trade_timestamp=q.last_trade_at,
                iv_basis=Basis.VENDOR,
                greeks_basis=Basis.VENDOR if has_greeks else Basis.NOT_PROVIDED,
                quality_flags=("DELAYED_15_MIN", "UNOFFICIAL_SOURCE", *extra),
                delta=greeks["delta"],
                gamma=greeks["gamma"] if has_greeks else None,
                theta=greeks["theta"] if has_greeks else None,
                vega=greeks["vega"] if has_greeks else None,
                rho=greeks["rho"] if has_greeks else None,
            )
        )
    flags = ["UNOFFICIAL_SOURCE", "DELAYED_15_MIN", "NO_TRADE_LEVEL_DATA"]
    validated = tuple(validate(c, now) for c in contracts)
    return ChainSnapshot(chain.underlying.lstrip("_^"), "cboe", now, spot,
                         "cboe delayed current_price", validated, tuple(flags),
                         tuple(sorted({c.expiration_date for c in contracts})))  # fmt: skip
