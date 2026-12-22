"""Vendor revision checks, run at upsert time (before the stored row is replaced).

Volume regression: a finished bar is re-delivered with identical OHLC but its volume
dropped to 0 or by more than `rules.volume_regression_drop` (90%). md.bars still stores the
vendor's latest delivery (faithful lineage; the old row is archived in md.bar_revisions by
trigger); this finding records the reason and both values and marks the bar SUSPECT.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from pqp.core.enums import CheckType, Interval, PriceAdjustment, Severity
from pqp.core.models import Bar
from pqp.market_data.quality.base import QualityIssue
from pqp.market_data.quality.rules import ACTIVE_BAR_RULES, RuleSet

BarKey = tuple[int, str, Interval, PriceAdjustment, datetime]
PRICE_FIELDS = ("open", "high", "low", "close")


@dataclass(frozen=True, slots=True)
class StoredBar:
    """The currently stored version of a bar (values + lineage)."""

    bar: Bar
    raw_ref_id: int | None
    revision: int


def bar_key(bar: Bar) -> BarKey:
    return (bar.instrument_id, bar.source, bar.interval, bar.adjustment, bar.bar_start_ts)


def detect_volume_regressions(
    stored: Mapping[BarKey, StoredBar],
    incoming: Sequence[Bar],
    *,
    rules: RuleSet = ACTIVE_BAR_RULES,
) -> list[QualityIssue]:
    keep_ratio = 1 - rules.volume_regression_drop
    issues = []
    for new in incoming:
        old = stored.get(bar_key(new))
        if old is None:
            continue
        prev = old.bar
        if not (prev.is_final and new.is_final):
            continue  # a forming bar legitimately changes
        if any(getattr(prev, f) != getattr(new, f) for f in PRICE_FIELDS):
            continue  # price revision: a normal vendor correction, handled elsewhere
        if prev.volume is None or prev.volume <= 0 or new.volume is None:
            continue
        if new.volume == 0 or new.volume < prev.volume * keep_ratio:
            pattern = "zeroed" if new.volume == 0 else "dropped_over_90pct"
            issues.append(
                QualityIssue(
                    check_type=CheckType.PRICE_ANOMALY,
                    severity=Severity.WARNING,
                    message=(
                        f"volume regression: finished bar re-delivered with identical prices, "
                        f"volume {prev.volume} -> {new.volume}"
                    ),
                    source=new.source,
                    instrument_id=new.instrument_id,
                    interval=new.interval,
                    affected_from=new.bar_start_ts,
                    affected_to=new.bar_start_ts,
                    record_ref={
                        "table": "md.bars",
                        "bar_start_ts": new.bar_start_ts.isoformat(),
                        "adjustment": new.adjustment.value,
                    },
                    details={
                        "kind": "volume_regression",
                        "pattern": pattern,
                        "rule_version": rules.version,
                        "previous_volume": str(prev.volume),
                        "new_volume": str(new.volume),
                        "previous_raw_ref_id": old.raw_ref_id,
                        "new_raw_ref_id": new.raw_ref_id,
                        "previous_received_at": prev.received_at.isoformat(),
                        "new_received_at": new.received_at.isoformat(),
                        "previous_revision": old.revision,
                        "reason": (
                            "vendor dropped volume of a finished bar without any price change; "
                            "previous value kept in md.bar_revisions"
                        ),
                    },
                )
            )
    return issues
