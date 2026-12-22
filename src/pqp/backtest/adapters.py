"""Future integration point for Phase 6 valuation outputs (Phase 7).

Phase 6 is NOT independently re-reviewed (V-15 / V-16 pending). Its records therefore enter
Phase 7 only as UNVERIFIED signal points (source prefix `phase6-valuation`), which strategies
ignore unless they explicitly set `allow_unverified=True` (results are then flagged). The PIT
standard is not relaxed: only HISTORICAL-mode records whose `pit_status` is COMPLETE are
accepted; the record's `as_of` (the valuation's own decision time) becomes known_at. This module
consumes plain mappings (Phase 6 `backtest_record`) and does not import pqp.valuation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from pqp.backtest.data import SignalPoint
from pqp.backtest.types import (
    PHASE6_REVIEW_STATUS,
    PHASE6_SIGNAL_PREFIX,
    PHASE6_SOURCE_PREFIX,
    Trust,
    finite,
)

FIELDS = ("valuation_score", "valuation_confidence", "bubble_risk_score", "overvaluation_score",
          "fundamentals_quality")  # fmt: skip


@dataclass(frozen=True, slots=True)
class AdapterResult:
    signals: tuple[SignalPoint, ...]
    rejected: tuple[tuple[int, str], ...]  # (record index, reason)
    review_status: str = PHASE6_REVIEW_STATUS


def phase6_valuation_signals(records: Sequence[Mapping[str, object]],
                             instrument_ids: Mapping[str, int]) -> AdapterResult:  # fmt: skip
    out: list[SignalPoint] = []
    rejected: list[tuple[int, str]] = []
    for i, r in enumerate(records):
        if r.get("mode") != "HISTORICAL":
            rejected.append((i, "not a HISTORICAL-mode valuation"))
            continue
        if r.get("pit_status") != "COMPLETE":
            rejected.append((i, f"pit_status {r.get('pit_status')} is not COMPLETE"))
            continue
        sym = r.get("symbol")
        if not isinstance(sym, str) or sym not in instrument_ids:
            rejected.append((i, "unknown symbol"))
            continue
        try:
            as_of = datetime.fromisoformat(str(r.get("as_of")))
        except ValueError:
            rejected.append((i, "invalid as_of"))
            continue
        if as_of.utcoffset() is None:
            rejected.append((i, "as_of is not timezone-aware"))
            continue
        version = str(r.get("version", "unknown"))
        for f in FIELDS:
            v = r.get(f)
            if isinstance(v, (int, float)) and finite(v):
                out.append(SignalPoint(instrument_ids[sym], f"{PHASE6_SIGNAL_PREFIX}{f}", float(v),
                                       as_of.date(), as_of, None, version,
                                       f"{PHASE6_SOURCE_PREFIX}:{version}",
                                       Trust.UNVERIFIED))  # fmt: skip
    return AdapterResult(tuple(out), tuple(rejected))
