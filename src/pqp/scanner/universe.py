"""R1-1: the scan universe (watchlist entries plus their benchmark mapping).

In memory only. Benchmarks come from the caller or configuration, never from code: the
scanner holds no stock -> ETF table. Instruments themselves can be taken from the existing
registry watchlist (`universe_from_registry`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any

from pqp.core.enums import AssetType
from pqp.core.models.instruments import SYMBOL_PATTERN
from pqp.instruments.registry import InstrumentRegistry

SYMBOL_RE = re.compile(SYMBOL_PATTERN)
MARKET_RE = re.compile(r"^[A-Z]{2,8}$")
EXCHANGE_RE = re.compile(r"^[A-Z0-9]{4}$")  # MIC
Key = tuple[str, str]  # (market, symbol)


class UniverseError(ValueError):
    pass


def _symbol(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise UniverseError(f"{name} must be a string")
    s = value.strip().upper()
    if not SYMBOL_RE.match(s):
        raise UniverseError(f"invalid {name} {value!r}")
    return s


def _optional_symbol(value: object, name: str) -> str | None:
    return None if value is None or value == "" else _symbol(value, name)


@dataclass(frozen=True, slots=True)
class UniverseEntry:
    symbol: str
    market: str = "US"
    exchange: str | None = None
    asset_type: AssetType = AssetType.STOCK
    enabled: bool = True
    benchmark_symbol: str | None = None  # market benchmark (e.g. an index ETF)
    sector: str | None = None
    sector_benchmark_symbol: str | None = None
    metadata: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    @property
    def key(self) -> Key:
        return (self.market, self.symbol)

    @classmethod
    def parse(cls, record: UniverseEntry | Mapping[str, Any] | str) -> UniverseEntry:
        """Validate and normalise one record (upper-case symbols / market)."""
        if isinstance(record, str):
            record = {"symbol": record}
        if isinstance(record, UniverseEntry):
            record = {
                "symbol": record.symbol, "market": record.market, "exchange": record.exchange,
                "asset_type": record.asset_type, "enabled": record.enabled,
                "benchmark_symbol": record.benchmark_symbol, "sector": record.sector,
                "sector_benchmark_symbol": record.sector_benchmark_symbol,
                "metadata": record.metadata,
            }  # fmt: skip
        unknown = set(record) - {f for f in cls.__dataclass_fields__}
        if unknown:
            raise UniverseError(f"unknown fields {sorted(unknown)}")
        market = str(record.get("market", "US")).strip().upper()
        if not MARKET_RE.match(market):
            raise UniverseError(f"invalid market {record.get('market')!r}")
        exchange = record.get("exchange")
        if exchange is not None:
            exchange = str(exchange).strip().upper()
            if not EXCHANGE_RE.match(exchange):
                raise UniverseError(f"invalid exchange MIC {record.get('exchange')!r}")
        try:
            asset_type = AssetType(record.get("asset_type", AssetType.STOCK))
        except ValueError:
            raise UniverseError(f"invalid asset_type {record.get('asset_type')!r}") from None
        enabled = record.get("enabled", True)
        if not isinstance(enabled, bool):
            raise UniverseError("enabled must be a boolean")
        sector = record.get("sector")
        if sector is not None and (not isinstance(sector, str) or not sector.strip()):
            raise UniverseError("sector must be a non-empty string")
        metadata = record.get("metadata") or {}
        if not isinstance(metadata, Mapping) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in metadata.items()
        ):
            raise UniverseError("metadata must map strings to strings")
        return cls(
            symbol=_symbol(record.get("symbol"), "symbol"),
            market=market,
            exchange=exchange,
            asset_type=asset_type,
            enabled=enabled,
            benchmark_symbol=_optional_symbol(record.get("benchmark_symbol"), "benchmark_symbol"),
            sector=sector.strip() if isinstance(sector, str) else None,
            sector_benchmark_symbol=_optional_symbol(
                record.get("sector_benchmark_symbol"), "sector_benchmark_symbol"
            ),
            metadata=MappingProxyType(dict(sorted(metadata.items()))),
        )


@dataclass(frozen=True, slots=True)
class AddReport:
    added: tuple[Key, ...]
    duplicates: tuple[Key, ...]  # already present: the first entry is kept, never overwritten
    rejected: tuple[tuple[str, str], ...]  # (record repr, reason)


class Universe:
    """Ordered, de-duplicated set of entries keyed by (market, symbol)."""

    def __init__(self, records: Iterable[UniverseEntry | Mapping[str, Any] | str] = ()) -> None:
        self._entries: dict[Key, UniverseEntry] = {}
        report = self.add_many(records)
        if report.rejected:
            raise UniverseError(f"invalid records: {list(report.rejected)}")

    def add_many(self, records: Iterable[UniverseEntry | Mapping[str, Any] | str]) -> AddReport:
        added: list[Key] = []
        duplicates: list[Key] = []
        rejected: list[tuple[str, str]] = []
        for record in records:
            try:
                entry = UniverseEntry.parse(record)
            except UniverseError as exc:
                rejected.append((repr(record), str(exc)))
                continue
            if entry.key in self._entries:
                duplicates.append(entry.key)
                continue
            self._entries[entry.key] = entry
            added.append(entry.key)
        return AddReport(tuple(added), tuple(duplicates), tuple(rejected))

    def add(self, record: UniverseEntry | Mapping[str, Any] | str) -> UniverseEntry:
        report = self.add_many([record])
        if report.rejected:
            raise UniverseError(report.rejected[0][1])
        if report.duplicates:
            raise UniverseError(f"duplicate entry {report.duplicates[0]}")
        return self._entries[report.added[0]]

    def get(self, symbol: str, market: str = "US") -> UniverseEntry:
        try:
            return self._entries[(market.upper(), symbol.upper())]
        except KeyError:
            raise UniverseError(f"{market}:{symbol} is not in the universe") from None

    def set_enabled(self, symbol: str, enabled: bool, market: str = "US") -> UniverseEntry:
        entry = replace(self.get(symbol, market), enabled=enabled)
        self._entries[entry.key] = entry
        return entry

    def enable(self, symbol: str, market: str = "US") -> UniverseEntry:
        return self.set_enabled(symbol, True, market)

    def disable(self, symbol: str, market: str = "US") -> UniverseEntry:
        return self.set_enabled(symbol, False, market)

    def entries(self) -> list[UniverseEntry]:
        return list(self._entries.values())

    def enabled(self) -> list[UniverseEntry]:
        return [e for e in self._entries.values() if e.enabled]

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[UniverseEntry]:
        return iter(self._entries.values())

    def benchmark_mapping(self) -> dict[str, dict[str, str | None]]:
        return {
            f"{e.market}:{e.symbol}": {
                "benchmark_symbol": e.benchmark_symbol,
                "sector": e.sector,
                "sector_benchmark_symbol": e.sector_benchmark_symbol,
            }
            for e in self._entries.values()
        }


def universe_from_registry(
    registry: InstrumentRegistry,
    watchlist: str,
    mapping: Mapping[str, Mapping[str, Any]] | None = None,
) -> Universe:
    """Members of an existing registry watchlist (read-only). `mapping` (by canonical symbol)
    supplies benchmark / sector / enabled settings; nothing is hard-coded."""
    mapping = mapping or {}
    universe = Universe()
    records: list[Mapping[str, Any]] = []
    for member in registry.watchlist(watchlist):
        inst = registry.get(member.instrument_id)
        extra = dict(mapping.get(inst.canonical_symbol, {}))
        records.append(
            {
                "symbol": inst.canonical_symbol,
                "market": inst.market,
                "exchange": inst.primary_exchange_mic,
                "asset_type": inst.asset_type,
                **extra,
            }
        )
    report = universe.add_many(records)
    if report.rejected:
        raise UniverseError(f"invalid watchlist records: {list(report.rejected)}")
    return universe
