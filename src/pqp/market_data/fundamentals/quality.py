"""Data-quality report for one SEC standardization and one FRED load (P2-4)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pqp.market_data.fundamentals.normalize import Standardization
from pqp.market_data.pit.store import AddStats, PitVersion


@dataclass(frozen=True, slots=True)
class QualityReport:
    source: str
    counts: Mapping[str, int]
    issues: tuple[str, ...]
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def clean(self) -> bool:
        return not self.issues


def sec_report(
    std: Standardization, adapter_issues: Iterable[str] = (), store: AddStats | None = None
) -> QualityReport:
    counts: Counter[str] = Counter(std.counts)
    if store is not None:
        counts["stored"] = store.added
        counts["store_duplicates"] = store.duplicates
    issues = (*adapter_issues, *std.issues)
    return QualityReport("sec_edgar", dict(counts), tuple(issues))


def fred_report(
    versions: Iterable[PitVersion], issues: Iterable[str] = (), store: AddStats | None = None
) -> QualityReport:
    counts: Counter[str] = Counter()
    for v in versions:
        counts["versions"] += 1
        counts["missing_values"] += v.value is None
    if store is not None:
        counts["stored"] = store.added
        counts["store_duplicates"] = store.duplicates
    return QualityReport("fred", dict(counts), tuple(issues))
