"""R1-6: JSON serialisation of scan results (in memory; the caller decides where it goes)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from enum import Enum
from math import isfinite
from typing import Any

from pqp.scanner.scanner import ScanResult


def to_plain(value: Any, *, include_detail: bool = True) -> Any:
    """Dataclasses / enums / datetimes / mappings -> JSON-compatible values. Non-finite floats
    are an error (P1 guarantees finite outputs; a NaN here would be a defect, not data)."""
    if is_dataclass(value) and not isinstance(value, type):
        out = {}
        for f in fields(value):
            if not include_detail and f.name == "dual":
                continue
            out[f.name] = to_plain(getattr(value, f.name), include_detail=include_detail)
        return out
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {
            str(k.value if isinstance(k, Enum) else k): to_plain(v, include_detail=include_detail)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        items = sorted(value) if isinstance(value, set | frozenset) else value
        return [to_plain(v, include_detail=include_detail) for v in items]
    if isinstance(value, float) and not isfinite(value):
        raise ValueError(f"non-finite number in scan result: {value!r}")
    return value


def to_json(result: ScanResult, *, include_detail: bool = True, indent: int | None = None) -> str:
    """`include_detail=False` drops each stock's full DualScore (factors, periods)."""
    return json.dumps(
        to_plain(result, include_detail=include_detail),
        ensure_ascii=False,
        sort_keys=True,
        indent=indent,
    )
