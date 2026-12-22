"""Data source priority resolution.

Rules live in ref.source_priority (database, editable without code changes). Each rule
is scoped by data category and optionally by asset type, instrument and interval.

Resolution for a request (category, asset_type, instrument_id, interval):
1. Keep active rules of the category whose non-NULL scope columns all match.
2. Only the most specific matching tier is used - an instrument override or an
   interval-specific rule *replaces* broader rules rather than merging with them, so an
   override can also remove a source. Specificity: instrument (4) > asset type (2) >
   interval (1); ties broken by the sum.
3. Order by priority (1 = preferred); drop sources the caller excludes (disabled,
   unhealthy, lacking the capability, quota exhausted). Remaining order = fallback chain.

Curated (best-value) selection additionally skips INVALID records and uses quality score
as a tie-breaker; that lives in the consolidation step, not here.
"""

from collections.abc import Iterable

from pydantic import Field

from pqp.core.enums import AssetType, DataCategory, Interval
from pqp.core.models import DomainModel


class PriorityRule(DomainModel):
    data_category: DataCategory
    source: str
    priority: int = Field(gt=0)
    asset_type: AssetType | None = None
    instrument_id: int | None = None
    interval: Interval | None = None
    is_active: bool = True

    @property
    def specificity(self) -> int:
        return (
            4 * (self.instrument_id is not None)
            + 2 * (self.asset_type is not None)
            + (self.interval is not None)
        )

    def matches(
        self, asset_type: AssetType | None, instrument_id: int | None, interval: Interval | None
    ) -> bool:
        return (
            (self.asset_type is None or self.asset_type == asset_type)
            and (self.instrument_id is None or self.instrument_id == instrument_id)
            and (self.interval is None or self.interval == interval)
        )


def resolve_sources(
    rules: Iterable[PriorityRule],
    category: DataCategory,
    *,
    asset_type: AssetType | None = None,
    instrument_id: int | None = None,
    interval: Interval | None = None,
    exclude: Iterable[str] = (),
) -> list[str]:
    """Ordered fallback chain of source codes for one request."""
    matching = [
        r
        for r in rules
        if r.is_active
        and r.data_category == category
        and r.matches(asset_type, instrument_id, interval)
    ]
    if not matching:
        return []
    top = max(r.specificity for r in matching)
    excluded = set(exclude)
    ordered = sorted(
        (r for r in matching if r.specificity == top), key=lambda r: (r.priority, r.source)
    )
    return [r.source for r in ordered if r.source not in excluded]
