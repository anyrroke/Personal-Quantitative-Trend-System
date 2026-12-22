"""Contract-shaped plain data (dicts / lists) from engine objects. Formatting only: no
financial computation happens here."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from math import isfinite
from typing import Any

from pqp.factors.types import MomentumResult, SafetyResult
from pqp.intelligence.news import ClassifiedItem
from pqp.intelligence.opportunity import Opportunity
from pqp.intelligence.risk import RiskScore

JSON = dict[str, Any]


def num(x: object) -> float | None:
    """A finite float or None (a NaN / Infinity is never serialised)."""
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    try:
        v = float(x)
    except OverflowError:
        return None
    return v if isfinite(v) else None


def iso(x: datetime | date | None) -> str | None:
    return None if x is None else x.isoformat()


def level_name(level: object) -> str | None:
    """R0..R4 or None (None = INSUFFICIENT_DATA, never R0)."""
    if level is None:
        return None
    name = getattr(level, "name", None)
    if isinstance(name, str) and name.startswith("R"):
        return name
    if isinstance(level, int) and not isinstance(level, bool) and 0 <= level <= 4:
        return f"R{level}"
    if isinstance(level, str) and level in {"R0", "R1", "R2", "R3", "R4"}:
        return level
    return None


def risk_summary(r: RiskScore | None) -> JSON:
    if r is None:
        return {
            "level": None,
            "anticipation": None,
            "confirmation": None,
            "coverage": None,
            "evidence": [],
            "counter_evidence": [],
        }
    return {
        "level": level_name(r.level),
        "anticipation": num(r.anticipation),
        "confirmation": num(r.confirmation),
        "coverage": num(r.coverage),
        "evidence": list(r.risk_evidence),
        "counter_evidence": list(r.counter_evidence),
    }


def momentum(m: MomentumResult | None) -> JSON:
    if m is None:
        return {
            "score": None,
            "grade": None,
            "confidence": None,
            "confidence_level": None,
            "flags": [],
            "refusal_reasons": [],
        }
    return {
        "score": num(m.score),
        "grade": m.grade,
        "confidence": num(m.confidence),
        "confidence_level": m.confidence_level.value,
        "flags": list(m.flags),
        "refusal_reasons": list(m.refusal_reasons),
    }


def safety(s: SafetyResult | None) -> JSON:
    if s is None:
        return {
            "score": None,
            "grade": None,
            "state": None,
            "confidence": None,
            "confidence_level": None,
            "data_status": None,
            "flags": [],
            "refusal_reasons": [],
        }
    return {
        "score": num(s.score),
        "grade": s.grade,
        "state": s.state.value if s.state else None,
        "confidence": num(s.confidence),
        "confidence_level": s.confidence_level.value,
        "data_status": s.data_status,
        "flags": list(s.flags),
        "refusal_reasons": list(s.refusal_reasons),
    }


def opportunity(o: Opportunity) -> JSON:
    zone = None
    if o.watch_zone is not None:
        lo, hi = num(o.watch_zone[0]), num(o.watch_zone[1])
        zone = [lo, hi] if lo is not None and hi is not None else None
    return {
        "type": o.type.value,
        "status": o.status.value,
        "generated_at": iso(o.generated_at),
        "expires_at": iso(o.expires_at),
        "momentum_score": num(o.momentum_score),
        "entry_safety_score": num(o.entry_safety_score),
        "bull_evidence": list(o.bull_evidence),
        "risk_evidence": list(o.risk_evidence),
        "invalidation": [
            c.description if c.level is None else f"{c.description} ({c.kind} {c.level:.4g})"
            for c in o.invalidation
        ],
        "watch_zone": zone,
    }


def news(items: Sequence[ClassifiedItem] | None) -> list[JSON]:
    return [
        {
            "title": c.item.title,
            "published_at": iso(c.item.published_at),
            "classification": c.evidence_type,
            "direction": c.direction,
        }
        for c in sorted(items or (), key=lambda c: c.item.published_at, reverse=True)
    ]


def plain(x: object) -> object:
    """JSON-safe plain data (finite numbers only)."""
    if isinstance(x, bool) or x is None or isinstance(x, str):
        return x
    if isinstance(x, int):
        return x
    if isinstance(x, float):
        return num(x)
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if isinstance(x, Mapping):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    value = getattr(x, "value", None)
    if isinstance(value, (str, int)):
        return value
    return str(x)
