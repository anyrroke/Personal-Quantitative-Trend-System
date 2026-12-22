"""R1-2: bar sources for the scanner.

`AdmittedBarSource` reads only through the data-admission layer (`load_bars`, purpose SIGNAL):
non-admitted bars never reach the scores, and each series keeps its manifest id and exclusion
count. `InMemoryBarSource` serves synthetic test data. Missing data is returned as None, never
as an empty or padded series.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Protocol

from sqlalchemy.orm import Session

from pqp.core.enums import AssetType, Interval, PriceAdjustment
from pqp.factors import BarPoint, PriceSeries
from pqp.instruments.registry import InstrumentRegistry
from pqp.market_data.access import DataRequest, NoReviews, Purpose, ReviewStore, load_bars


class ScanDataError(RuntimeError):
    """Data for one instrument could not be loaded (the scan continues with the others)."""


class BarSource(Protocol):
    def load(
        self, symbol: str, market: str, interval: Interval, as_of: datetime
    ) -> PriceSeries | None: ...

    def describe(self) -> Mapping[str, object]: ...


# P1 aggregates weekly bars from daily ones, so only these are loaded
DEFAULT_INTERVALS: tuple[Interval, ...] = (Interval.M5, Interval.M15, Interval.H1, Interval.D1)

# calendar-day lookbacks that cover the P1 minimum histories (C5) with margin
DEFAULT_LOOKBACK: Mapping[Interval, timedelta] = MappingProxyType({
    Interval.M5: timedelta(days=30), Interval.M15: timedelta(days=30),
    Interval.H1: timedelta(days=60), Interval.D1: timedelta(days=1000),
})  # fmt: skip

# yfinance stores stocks / ETFs split-adjusted (SPLIT) and indices raw (NONE)
DEFAULT_BASIS: Mapping[AssetType, PriceAdjustment] = MappingProxyType(
    {AssetType.STOCK: PriceAdjustment.SPLIT, AssetType.ETF: PriceAdjustment.SPLIT,
     AssetType.INDEX: PriceAdjustment.NONE}
)  # fmt: skip


@dataclass
class InMemoryBarSource:
    """Pre-built series keyed by (market, symbol) then interval (SYNTHETIC / test use)."""

    series: Mapping[tuple[str, str], Mapping[Interval, PriceSeries]]
    failing: frozenset[tuple[str, str]] = frozenset()  # simulate a broken data feed
    calls: list[tuple[str, str, Interval]] = field(default_factory=list)

    def load(
        self, symbol: str, market: str, interval: Interval, as_of: datetime
    ) -> PriceSeries | None:
        self.calls.append((market, symbol, interval))
        if (market, symbol) in self.failing:
            raise ScanDataError(f"simulated feed failure for {market}:{symbol}")
        return self.series.get((market, symbol), {}).get(interval)

    def describe(self) -> Mapping[str, object]:
        return {"kind": "in-memory", "instruments": len(self.series)}


def _price(value: object) -> float:
    """A missing stored price becomes NaN, which P1 counts as an INVALID bar (never as data)."""
    return float("nan") if value is None else float(value)  # type: ignore[arg-type]


class AdmittedBarSource:
    """Admitted bars from the database through `load_bars(purpose=SIGNAL)` (read-only)."""

    def __init__(
        self,
        session: Session,
        source: str = "yfinance",
        basis: Mapping[AssetType, PriceAdjustment] = DEFAULT_BASIS,
        lookback: Mapping[Interval, timedelta] = DEFAULT_LOOKBACK,
        reviews: ReviewStore | None = None,
    ) -> None:
        self.session = session
        self.source = source
        self.basis = basis
        self.lookback = lookback
        self.reviews = reviews or NoReviews()
        self._registry = InstrumentRegistry(session, actor="scanner-readonly")

    def describe(self) -> Mapping[str, object]:
        return {
            "kind": "admitted-bars",
            "purpose": Purpose.SIGNAL.value,
            "source": self.source,
            "basis": {k.value: v.value for k, v in self.basis.items()},
            "lookback_days": {k.value: v.days for k, v in self.lookback.items()},
        }

    def load(
        self, symbol: str, market: str, interval: Interval, as_of: datetime
    ) -> PriceSeries | None:
        found = self._registry.find(symbol, market=market)
        if not found:
            raise ScanDataError(f"{market}:{symbol} is not a live registered instrument")
        if len(found) > 1:  # never guess identity from a symbol
            kinds = sorted(i.asset_type.value for i in found)
            raise ScanDataError(f"{market}:{symbol} is ambiguous ({', '.join(kinds)})")
        inst = found[0]
        basis = self.basis.get(inst.asset_type)
        if basis is None:
            raise ScanDataError(f"no price basis configured for {inst.asset_type.value}")
        request = DataRequest(
            instrument_ids=(inst.instrument_id,),
            interval=interval,
            price_basis=basis,
            source=self.source,
            purpose=Purpose.SIGNAL,
            start=as_of - self.lookback[interval],
            end=as_of,
        )
        data = load_bars(self.session, request, self.reviews, now=as_of)
        if not data.bars:
            return None
        bars = tuple(
            BarPoint(
                ts=b.bar_start_ts,
                open=_price(b.open),
                high=_price(b.high),
                low=_price(b.low),
                close=_price(b.close),
                volume=None if b.volume is None else float(b.volume),
            )
            for b in data.bars
        )
        excluded: dict[str, int] = {}
        for g in data.manifest.groups:
            if not g.used:
                excluded[g.admission] = excluded.get(g.admission, 0) + g.count
        return PriceSeries(
            instrument_id=inst.instrument_id,
            symbol=inst.canonical_symbol,
            asset_type=inst.asset_type,
            interval=interval,
            basis=basis,
            source=self.source,
            bars=bars,
            excluded=excluded,
            manifest_id=data.manifest.manifest_id,
        )
