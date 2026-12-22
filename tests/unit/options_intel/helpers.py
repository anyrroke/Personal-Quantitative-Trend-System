"""SYNTHETIC option chains for tests: prices from Black-Scholes with a known smile, so every
expected metric can be checked independently. Not market data."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

from pqp.options_intel import bs
from pqp.options_intel.contracts import ChainSnapshot, OptionContract, validate, with_model_greeks

NOW = datetime(2026, 12, 18, 21, 0, tzinfo=UTC)
R = 0.04


def smile(k: float, s: float, base: float, put_skew: float = 0.6, curv: float = 0.8) -> float:
    m = math.log(k / s)
    return max(0.05, base - put_skew * m * base + curv * m * m)


def chain(
    symbol: str = "AAPL",
    spot: float = 100.0,
    base_iv: float = 0.30,
    days: tuple[int, ...] = (9, 30, 58, 93),
    put_skew: float = 0.6,
    call_oi: float = 1000.0,
    put_oi: float = 1000.0,
    volume_scale: float = 1.0,
    provider: str = "yahoo_market",
    iv_for_days: dict[int, float] | None = None,
    now: datetime = NOW,
    source_age: timedelta = timedelta(minutes=20),
) -> ChainSnapshot:
    contracts = []
    for d in days:
        e = (now + timedelta(days=d)).date()
        t = (datetime(e.year, e.month, e.day, 21, tzinfo=UTC) - now).total_seconds() / (365 * 86400)
        b = (iv_for_days or {}).get(d, base_iv)
        for k in [spot * x / 100 for x in range(70, 131, 2)]:
            iv = smile(k, spot, b, put_skew)
            for call in (True, False):
                p = bs.price(call, spot, k, t, R, 0.0, iv)
                moneyness = abs(math.log(k / spot))
                oi = (call_oi if call else put_oi) * math.exp(-8 * moneyness)
                c = OptionContract(
                    underlying_symbol=symbol,
                    contract_symbol=f"{symbol}{e:%y%m%d}{'C' if call else 'P'}{k:08.2f}",
                    expiration_date=e,
                    strike=round(k, 4),
                    option_type="CALL" if call else "PUT",
                    provider=provider,
                    source_timestamp=now - source_age,
                    ingestion_timestamp=now,
                    bid=round(p * 0.98, 4),
                    ask=round(p * 1.02 + 0.01, 4),
                    last=round(p, 4),
                    volume=round(oi * 0.3 * volume_scale),
                    open_interest=round(oi),
                    implied_volatility=iv,
                    underlying_price=spot,
                )
                contracts.append(with_model_greeks(validate(c, now), spot, now, R))
    return ChainSnapshot(symbol, provider, now, spot, "test quote", tuple(contracts))


def closes(n: int = 300, vol: float = 0.25, seed: int = 3, start: float = 100.0) -> list[float]:
    import random

    rng = random.Random(seed)
    out = [start]
    for _ in range(n - 1):
        out.append(out[-1] * math.exp(rng.gauss(0, vol / math.sqrt(252))))
    return out


def day(i: int) -> date:
    return date(2010, 1, 1) + timedelta(days=i)
