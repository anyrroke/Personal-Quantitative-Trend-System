"""Shared vocabulary: status, data-quality flags, metric records and input fingerprints."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any

ENGINE_VERSION = "portfolio-risk-v1"
CALIBRATION = "UNCALIBRATED"
PERIODS_PER_YEAR = 252
NO_EXECUTION = (
    "Research only: simulated weights and suggestions for a human decision. Nothing here places "
    "orders, rebalances or changes a real portfolio or broker account."
)

# statuses (worst last)
OK = "OK"
PARTIAL = "PARTIAL"
INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
INFEASIBLE = "INFEASIBLE"
INVALID_INPUT = "INVALID_INPUT"
_ORDER = (OK, PARTIAL, INSUFFICIENT_DATA, INFEASIBLE, INVALID_INPUT)

# data-quality flags (section 7 of the requirements)
MISSING_DATA = "MISSING_DATA"
STALE_DATA = "STALE_DATA"
INCOMPLETE_HISTORY = "INCOMPLETE_HISTORY"
INVALID_PRICE = "INVALID_PRICE"
CORPORATE_ACTION_ADJUSTED = "CORPORATE_ACTION_ADJUSTED"
INSUFFICIENT_SAMPLE = "INSUFFICIENT_SAMPLE"
MODEL_INSTABILITY = "MODEL_INSTABILITY"
UNSUPPORTED_ASSET = "UNSUPPORTED_ASSET"
INFEASIBLE_OPTIMIZATION = "INFEASIBLE_OPTIMIZATION"


class RiskError(ValueError):
    """Invalid input that cannot be analysed honestly (reported as INVALID_INPUT)."""


def worst(statuses: Iterable[str]) -> str:
    out = OK
    for s in statuses:
        if s in _ORDER and _ORDER.index(s) > _ORDER.index(out):
            out = s
    return out


def finite(x: Any) -> bool:
    return isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x)


def metric(value: float | None, formula: str, status: str | None = None, *,
           unit: str = "", reason: str | None = None,
           inputs: Mapping[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """One reported number with how it was computed. A value that cannot be computed is None with
    a reason - never 0."""
    ok = value is not None and finite(value)
    return {
        "value": float(value) if ok and value is not None else None,
        "status": status or (OK if ok else INSUFFICIENT_DATA),
        "formula": formula,
        "unit": unit,
        "reason": reason,
        "inputs": dict(inputs or {}),
    }


def _plain(o: Any) -> Any:
    if is_dataclass(o) and not isinstance(o, type):
        return _plain(asdict(o))
    if isinstance(o, Enum):
        return o.value
    if isinstance(o, datetime | date):
        return o.isoformat()
    if isinstance(o, Mapping):
        return {str(k): _plain(v) for k, v in sorted(o.items(), key=lambda kv: str(kv[0]))}
    if isinstance(o, list | tuple | set | frozenset):
        items = [_plain(v) for v in o]
        return sorted(items, key=repr) if isinstance(o, set | frozenset) else items
    if isinstance(o, float):
        return None if not math.isfinite(o) else round(o, 12)
    return o


def fingerprint(*parts: Any) -> str:
    """Stable SHA-256 (first 16 hex) of the canonical JSON of the inputs: the input version."""
    raw = json.dumps([_plain(p) for p in parts], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def jsonable(o: Any) -> Any:
    """JSON-safe copy: NaN / inf -> None, dates -> ISO, dataclasses / enums -> plain."""
    if is_dataclass(o) and not isinstance(o, type):
        return jsonable(asdict(o))
    if isinstance(o, Enum):
        return o.value
    if isinstance(o, datetime | date):
        return o.isoformat()
    if isinstance(o, Mapping):
        return {str(k): jsonable(v) for k, v in o.items()}
    if isinstance(o, list | tuple):
        return [jsonable(v) for v in o]
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return o
