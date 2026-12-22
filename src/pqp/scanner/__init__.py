"""R-1 multi-stock scanner: runs the accepted P1 Factor Library over a universe.

Read-only: it loads admitted bars, evaluates each instrument independently and returns an
in-memory, JSON-serialisable result. No persistence, no trading instructions.
"""

from pqp.scanner.report import to_json, to_plain
from pqp.scanner.scanner import RankEntry, Scanner, ScanResult, StockResult, StockStatus
from pqp.scanner.sources import (
    DEFAULT_INTERVALS,
    AdmittedBarSource,
    BarSource,
    InMemoryBarSource,
    ScanDataError,
)
from pqp.scanner.universe import AddReport, Universe, UniverseEntry, UniverseError

__all__ = [
    "DEFAULT_INTERVALS",
    "AddReport",
    "AdmittedBarSource",
    "BarSource",
    "InMemoryBarSource",
    "RankEntry",
    "ScanDataError",
    "ScanResult",
    "Scanner",
    "StockResult",
    "StockStatus",
    "Universe",
    "UniverseEntry",
    "UniverseError",
    "to_json",
    "to_plain",
]
