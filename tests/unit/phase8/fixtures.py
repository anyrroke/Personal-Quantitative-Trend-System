"""SYNTHETIC TEST DATA for the Phase 8 portfolio / risk tests.

Deterministic artificial price paths (fixed seeds), labelled SYNTHETIC-TEST-DATA: not real market
data, used only inside tests, never written anywhere. Sessions are weekdays; known_at = 21:00 UTC
on the session date (after a US close).
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from pqp.portfolio.contract import Holding, InstrumentData, PortfolioInput, PricePoint

SRC = "SYNTHETIC-TEST-DATA"
AS_OF = datetime(2026, 11, 30, 22, 0, tzinfo=UTC)


def weekdays(n: int, end: date = date(2026, 11, 30)) -> list[date]:
    out: list[date] = []
    d = end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def known(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)


def path(n: int, drift: float, vol: float, seed: int, start: float = 100.0) -> list[float]:
    rng = random.Random(seed)
    out, p = [], start
    for _ in range(n):
        p *= 1 + rng.gauss(drift, vol)
        out.append(round(p, 6))
    return out


def points(closes: Sequence[float], days: Sequence[date] | None = None,
           volume: float | None = 1e6) -> tuple[PricePoint, ...]:  # fmt: skip
    days = list(days or weekdays(len(closes)))
    return tuple(PricePoint(d, c, known(d), c * 1.01, c * 0.99, volume, is_final=True)
                 for d, c in zip(days, closes, strict=True))  # fmt: skip


def inst(i: int, closes: Sequence[float], **kw: object) -> InstrumentData:
    return InstrumentData(i, points(closes), "SPLIT_DIVIDEND", SRC, **kw)  # type: ignore[arg-type]


def market(n_inst: int = 4, n: int = 300, seed: int = 1) -> dict[int, InstrumentData]:
    return {i: inst(i, path(n, 0.0004, 0.01 + 0.004 * i, seed + i)) for i in range(1, n_inst + 1)}


SECTORS = {1: "TECH", 2: "TECH", 3: "HEALTH", 4: "ENERGY", 5: "FINANCE"}


def portfolio(n_inst: int = 4, qty: float = 100.0, cash: float = 10_000.0,
              mkt: dict[int, InstrumentData] | None = None,
              **kw: object) -> PortfolioInput:  # fmt: skip
    holdings = tuple(Holding(i, f"ZZP{i}", qty, 90.0, SECTORS.get(i)) for i in range(1, n_inst + 1))
    return PortfolioInput(AS_OF, "USD", cash, holdings, mkt or market(n_inst), **kw)  # type: ignore[arg-type]
