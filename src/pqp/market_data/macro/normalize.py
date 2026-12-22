"""FRED vintage rows -> point-in-time versions with explicit unit scaling (P2-2 / P2-4).

Transform `fred-standardize-v1`:
* each (series, observation_date, realtime_start) row is one version, public from the end of
  its realtime_start date (conservative); a later revision is a NEW version, so revisions can
  never change what an earlier evaluation saw;
* the raw string is kept; '.' stays missing (None) - never filled or interpolated;
* normalized_value = value x scale, where scale comes only from a recognised units prefix
  ("Thousands of", "Millions of", "Billions of"); unknown units keep scale 1 and are flagged.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from pqp.core.models.pit import MacroSeriesInfo, MacroVintageValue
from pqp.market_data.pit.store import PitVersion, PublicationBasis

TRANSFORM_VERSION = "fred-standardize-v1"
PUBLICATION_RULE = "fred-pub-v1"  # vintage date -> next 00:00 America/Chicago
DATASET = "fred_obs"
SCALES: Mapping[str, Decimal] = {
    "Thousands of ": Decimal(1_000),
    "Millions of ": Decimal(1_000_000),
    "Billions of ": Decimal(1_000_000_000),
}
UNSCALED_PREFIXES = ("Percent", "Index", "Number", "Dollars")


@dataclass(frozen=True, slots=True)
class UnitScale:
    scale: Decimal
    base_unit: str
    recognised: bool


def unit_scale(units: str) -> UnitScale:
    for prefix, scale in SCALES.items():
        if units.startswith(prefix):
            return UnitScale(scale, units[len(prefix) :], True)
    return UnitScale(Decimal(1), units, units.startswith(UNSCALED_PREFIXES))


@dataclass(frozen=True, slots=True)
class MacroPoint:
    series_id: str
    observation_date: date
    realtime_start: date
    realtime_end: date | None
    raw_value: str
    value: Decimal | None
    normalized_value: Decimal | None
    scale: Decimal
    units: str | None
    base_unit: str | None
    frequency: str | None
    seasonal_adjustment: str | None
    transform_version: str = TRANSFORM_VERSION


def to_versions(
    rows: Iterable[MacroVintageValue], info: MacroSeriesInfo | None = None
) -> tuple[list[PitVersion], list[str]]:
    issues: list[str] = []
    scale = unit_scale(info.units) if info else UnitScale(Decimal(1), "", False)
    if info and not scale.recognised:
        issues.append(f"{info.source_series_id}: units {info.units!r} not recognised; scale 1")
    if info is None:
        issues.append("series metadata missing: units / frequency unknown, values unscaled")
    out = []
    for r in rows:
        point = MacroPoint(
            series_id=r.source_series_id,
            observation_date=r.observation_date,
            realtime_start=r.realtime_start,
            realtime_end=r.realtime_end,
            raw_value=r.raw_value,
            value=r.value,
            normalized_value=None if r.value is None else r.value * scale.scale,
            scale=scale.scale,
            units=info.units if info else None,
            base_unit=scale.base_unit if info else None,
            frequency=info.frequency_short if info else None,
            seasonal_adjustment=info.seasonal_adjustment_short if info else None,
        )
        out.append(
            PitVersion(
                dataset=DATASET,
                entity=r.source_series_id,
                field="value",
                period=(r.observation_date,),
                value=point.normalized_value,
                published_at=r.published_at,
                retrieved_at=r.knowledge_time,
                source_id=f"{r.source_series_id}@{r.realtime_start.isoformat()}",
                vintage_date=r.realtime_start,
                payload=point,
                publication_basis=PublicationBasis.FRED_VINTAGE_END_OF_DAY,
                publication_rule=PUBLICATION_RULE,
                publication_reason="initial observation",
            )
        )
    return out, issues


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    series_id: str
    name: str
    frequency: str
    units: str
    seasonal_adjustment: str
    verification: str


def load_catalog(path: Path) -> list[CatalogEntry]:
    raw: Any = yaml.safe_load(path.read_text())
    out = []
    for item in raw["series"]:
        out.append(
            CatalogEntry(
                series_id=str(item["id"]),
                name=str(item["name"]),
                frequency=str(item["frequency"]),
                units=str(item["units"]),
                seasonal_adjustment=str(item["sa"]),
                verification=str(item["verification"]),
            )
        )
    ids = [e.series_id for e in out]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate series id in macro catalog")
    return out
