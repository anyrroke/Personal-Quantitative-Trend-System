"""Point-in-time replay and evaluation. At each step t only signals with known_at <= t are given
to the detector pipeline (the caller supplies signals computed from data available at their own
known_at); post-event data can therefore never build a pre-event signal. Metrics per event:
detected before public time, lead time, missed; false positives = Level >= threshold alerts with
no event inside `horizon` after them."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pqp.intelligence.prenews.config import PreNewsConfig
from pqp.intelligence.prenews.levels import AlertLevel, assess
from pqp.intelligence.prenews.signals import Signal


@dataclass(frozen=True, slots=True)
class EventCase:
    event_key: str
    public_at: datetime  # earliest public / official confirmation (as documented)


@dataclass(frozen=True, slots=True)
class StepResult:
    t: datetime
    level: AlertLevel
    evidence: float
    groups: int


@dataclass(frozen=True, slots=True)
class ReplayResult:
    steps: tuple[StepResult, ...]
    first_alert_at: datetime | None
    detected_before_public: bool
    lead_time: timedelta | None
    false_alert_steps: int
    notes: tuple[str, ...]


def replay(signals: Sequence[Signal], times: Sequence[datetime], case: EventCase | None,
           cfg: PreNewsConfig, threshold: AlertLevel = AlertLevel.CORRELATED,
           horizon: timedelta = timedelta(days=3)) -> ReplayResult:  # fmt: skip
    steps = []
    for t in times:
        visible = [s for s in signals if s.known_at <= t]  # PIT: nothing known after t
        a = assess(visible, t, cfg)
        steps.append(StepResult(t, a.level, a.evidence, len(a.groups)))
    alerts = [
        s for s in steps if s.level >= threshold and s.level < AlertLevel.VERIFIED_MAJOR_EVENT
    ]
    first = alerts[0].t if alerts else None
    notes = []
    if case is None:
        return ReplayResult(tuple(steps), first, False, None, len(alerts), ("no event: every "
                            "alert is a false positive",))  # fmt: skip
    pre = [s for s in alerts if s.t < case.public_at]
    false_steps = len([s for s in pre if case.public_at - s.t > horizon])
    det = bool([s for s in pre if case.public_at - s.t <= horizon])
    lead = (
        case.public_at - min(s.t for s in pre if case.public_at - s.t <= horizon) if det else None
    )
    if not det:
        notes.append("missed: no Level >= threshold alert inside the horizon before public time")
    return ReplayResult(tuple(steps), first, det, lead, false_steps, tuple(notes))


def precision_recall(results: Sequence[tuple[ReplayResult, bool]]) -> dict[str, float | None]:
    """results = (replay result, an event really happened in the window)."""
    tp = sum(1 for r, ev in results if ev and r.detected_before_public)
    fn = sum(1 for r, ev in results if ev and not r.detected_before_public)
    fp = sum(1 for r, ev in results if not ev and r.first_alert_at is not None)
    return {
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "tp": tp,
        "fp": fp,
        "fn": fn,
    }
