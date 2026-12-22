"""Pre-news alerts: one alert per event cluster inside the dedup window (later evidence UPDATES
it); the alert text always states what is NOT claimed. Monitoring frequency recommendation is
bounded below by each provider's own minimum interval."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from pqp.intelligence.prenews.config import PreNewsConfig
from pqp.intelligence.prenews.levels import LEVEL_TEXT, AlertLevel, Assessment

DISCLAIMER = (
    "Observable market / news anomalies only. This is NOT a claim that news is known, "
    "leaked, confirmed or imminent, NOT evidence of inside information and NOT a "
    "trading signal. Prediction-market prices are price-implied, not forecasts."
)


@dataclass(frozen=True, slots=True)
class PreNewsAlert:
    alert_id: str
    event_key: str
    level: AlertLevel
    first_at: datetime
    updated_at: datetime
    revision: int
    signals: tuple[str, ...]  # human-readable evidence lines (source + times)
    affected: tuple[str, ...]
    supporting: tuple[str, ...]
    contradicting: tuple[str, ...]
    limitations: tuple[str, ...]
    reasons: tuple[str, ...]
    history: tuple[tuple[str, int], ...] = ()
    disclaimer: str = DISCLAIMER

    def render(self) -> str:
        head = ("VERIFIED MAJOR EVENT" if self.level is AlertLevel.VERIFIED_MAJOR_EVENT
                else "PRE-NEWS ANOMALY DETECTED")  # fmt: skip
        contra = [f"* {c}" for c in self.contradicting] or ["* none recorded"]
        lines = [head, f"Event Cluster: {self.event_key}", f"Alert Level: {LEVEL_TEXT[self.level]}",
                 "Detected Signals:", *[f"* {s}" for s in self.signals],
                 "Affected Assets:", *[f"* {a}" for a in self.affected],
                 "Contradicting evidence:", *contra,
                 "Limitations:", *[f"* {x}" for x in self.limitations],
                 self.disclaimer]  # fmt: skip
        return "\n".join(lines)


@dataclass
class PreNewsAlertBook:
    cfg: PreNewsConfig
    alerts: dict[str, PreNewsAlert] = field(default_factory=dict)

    def update(
        self, event_key: str, a: Assessment, now: datetime,
        affected: Sequence[str] = (), contradicting: Sequence[str] = (),
    ) -> PreNewsAlert | None:  # fmt: skip
        if a.level < AlertLevel.CORRELATED:
            return None  # Level 0 / 1 are monitored, not alerted
        lines = tuple(f"{g.signal.kind} [{g.family.value}] {g.signal.evidence} — source "
                      f"{g.signal.source}, observed {g.signal.observed_at.isoformat()}, known "
                      f"{g.signal.known_at.isoformat()}" for g in a.groups)  # fmt: skip
        lim = tuple(sorted({f for g in a.groups for f in g.signal.flags}))
        cur = self.alerts.get(event_key)
        if cur is not None and (now - cur.updated_at).total_seconds() <= self.cfg.dedup_window_s:
            upd = replace(cur, level=max(cur.level, a.level), updated_at=now,
                          revision=cur.revision + 1, signals=lines, reasons=a.reasons,
                          limitations=lim, contradicting=tuple(contradicting),
                          affected=tuple(sorted({*cur.affected, *affected})),
                          history=(*cur.history, (now.isoformat(), int(a.level))))  # fmt: skip
            self.alerts[event_key] = upd
            return upd
        aid = hashlib.sha256(f"{event_key}|{now.isoformat()}".encode()).hexdigest()[:16]
        alert = PreNewsAlert(aid, event_key, a.level, now, now, 1, lines, tuple(sorted(affected)),
                             lines, tuple(contradicting), lim, a.reasons,
                             ((now.isoformat(), int(a.level)),))  # fmt: skip
        self.alerts[event_key] = alert
        return alert


def monitoring_interval(level: AlertLevel, cfg: PreNewsConfig,
                        provider_min_s: Mapping[str, float]) -> dict[str, float]:  # fmt: skip
    """Seconds between polls per provider: boosted at Level >= 2, never below the provider's
    own documented minimum."""
    want = cfg.boosted_interval_s if level >= AlertLevel.CORRELATED else cfg.base_interval_s
    return {p: max(want, m) for p, m in provider_min_s.items()}
