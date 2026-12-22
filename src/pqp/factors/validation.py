"""Step 1: input validation. Bad bars are excluded and counted, never repaired (C7)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from pqp.core.enums import Interval
from pqp.factors.types import BarPoint, FactorInput, PriceSeries


class FactorInputError(ValueError):
    """The input as a whole cannot be evaluated (e.g. naive timestamps)."""


def require_aware(ts: datetime, name: str) -> None:
    if ts.tzinfo is None or ts.utcoffset() is None:
        raise FactorInputError(f"{name} must be timezone-aware, got naive {ts!r}")


def bar_problem(bar: BarPoint) -> str | None:
    """Why a bar is unusable, or None. Prices must be finite and positive and consistent."""
    if bar.ts.tzinfo is None or bar.ts.utcoffset() is None:
        return "naive timestamp"
    prices = (bar.open, bar.high, bar.low, bar.close)
    if not all(isinstance(p, float | int) and isfinite(p) for p in prices):
        return "non-finite price"
    if min(prices) <= 0:
        return "non-positive price"
    if bar.high < bar.low:
        return "high below low"
    if bar.high < max(bar.open, bar.close) or bar.low > min(bar.open, bar.close):
        return "open/close outside high-low range"
    if bar.volume is not None and (not isfinite(bar.volume) or bar.volume < 0):
        return "invalid volume"
    return None


@dataclass(frozen=True, slots=True)
class ValidatedBars:
    bars: tuple[BarPoint, ...]  # valid, final, unique timestamps, ascending
    invalid: int
    duplicate: int
    provisional: int
    total: int


def validate_bars(series: PriceSeries) -> ValidatedBars:
    """Drop invalid, duplicate-timestamp and not-final bars. Duplicates are all dropped: a
    repeated timestamp cannot be trusted and must not count towards the history length."""
    invalid = provisional = 0
    candidates: list[BarPoint] = []
    for bar in series.bars:
        if bar_problem(bar) is not None:
            invalid += 1
        elif not bar.is_final:
            provisional += 1
        else:
            candidates.append(bar)
    counts: dict[datetime, int] = {}
    for bar in candidates:
        counts[bar.ts] = counts.get(bar.ts, 0) + 1
    unique = [b for b in candidates if counts[b.ts] == 1]
    duplicate = len(candidates) - len(unique)
    unique.sort(key=lambda b: b.ts)
    return ValidatedBars(tuple(unique), invalid, duplicate, provisional, len(series.bars))


def validate_input(inp: FactorInput) -> None:
    require_aware(inp.as_of, "as_of")
    for label, mapping in (
        ("series", inp.series),
        ("market_benchmark", inp.market_benchmark or {}),
        ("sector_benchmark", inp.sector_benchmark or {}),
    ):
        for interval, series in mapping.items():
            if series.interval is not interval:
                raise FactorInputError(
                    f"{label}[{interval.value}] holds {series.interval.value} bars"
                )


# ---- canonical digest of the input (traceability) -------------------------------------------


def _bar_record(bar: BarPoint) -> list[object]:
    return [
        bar.ts.isoformat(),
        repr(float(bar.open)),
        repr(float(bar.high)),
        repr(float(bar.low)),
        repr(float(bar.close)),
        None if bar.volume is None else repr(float(bar.volume)),
        bar.is_final,
        None if bar.session is None else bar.session.value,
    ]


def _series_record(series: PriceSeries) -> dict[str, object]:
    return {
        "instrument_id": series.instrument_id,
        "symbol": series.symbol,
        "asset_type": series.asset_type.value,
        "interval": series.interval.value,
        "basis": series.basis.value,
        "source": series.source,
        "manifest_id": series.manifest_id,
        "split_dates": [d.isoformat() for d in series.split_dates],
        "excluded": dict(sorted(series.excluded.items())),
        "bars": [_bar_record(b) for b in series.bars],
    }


def _mapping_record(mapping: Mapping[Interval, PriceSeries] | None) -> object:
    if mapping is None:
        return None
    return {k.value: _series_record(v) for k, v in sorted(mapping.items(), key=lambda i: i[0])}


def input_digest(inp: FactorInput, extra: Iterable[tuple[str, object]] = ()) -> str:
    record = {
        "as_of": inp.as_of.isoformat(),
        "calendar_code": inp.calendar_code,
        "series": _mapping_record(inp.series),
        "market_benchmark": _mapping_record(inp.market_benchmark),
        "sector_benchmark": _mapping_record(inp.sector_benchmark),
        "extension_keys": sorted(inp.extensions),
        **dict(extra),
    }
    payload = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()
