"""Alert levels (rule `prenews-v1`). The level is NOT the number of signals:

1. usable signals: known_at <= now, age <= max_signal_age_s, strength >= z_threshold;
2. each independence group counts ONCE (its strongest signal) - correlated signals from one tape
   / one event market / one news cluster are not independent evidence;
3. evidence of a group = min(strength / z_threshold, 3) x reliability x (1 - false-positive rate
   of its kind) x persistence factor (0.5 single observation .. 1.0 at `persistence_bars`)
   x freshness (1 .. 0.5 at max age) x 0.5 when the signal is LOW_LIQUIDITY;
4. Level 0: no usable signal. Level 1: usable signals from ONE family only.
   Level 2: >= 2 families AND combined evidence >= level2_evidence.
   Level 3: Level 2 AND cross-market confirmation (a CROSS_ASSET or STOCK group besides the
   others) AND high-severity category AND evidence >= level3_evidence AND persistence.
   Level 4: a usable OFFICIAL confirmation (primary source) - verification, not anomaly.
Every decision lists its reasons; nothing is labelled as known / leaked / imminent news."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum

from pqp.intelligence.prenews.config import PreNewsConfig
from pqp.intelligence.prenews.signals import Family, Signal


class AlertLevel(IntEnum):
    NORMAL = 0
    SINGLE_SOURCE = 1
    CORRELATED = 2
    HIGH_IMPACT_POTENTIAL = 3
    VERIFIED_MAJOR_EVENT = 4


LEVEL_TEXT = {
    0: "Level 0 — Normal Monitoring",
    1: "Level 1 — Single Source Anomaly",
    2: "Level 2 — Multi-Source Correlated Anomaly",
    3: "Level 3 — High Impact Potential Event",
    4: "Level 4 — Verified Major Event",
}


@dataclass(frozen=True, slots=True)
class GroupEvidence:
    group: str
    family: Family
    signal: Signal
    evidence: float


@dataclass(frozen=True, slots=True)
class Assessment:
    level: AlertLevel
    evidence: float
    groups: tuple[GroupEvidence, ...]
    reasons: tuple[str, ...]
    families: tuple[str, ...]


def usable(signals: Sequence[Signal], now: datetime, cfg: PreNewsConfig) -> list[Signal]:
    return [s for s in signals if s.known_at <= now
            and (now - s.known_at).total_seconds() <= cfg.max_signal_age_s
            and (s.official or abs(s.strength) >= cfg.z_threshold)]  # fmt: skip


def _evidence(s: Signal, now: datetime, cfg: PreNewsConfig) -> float:
    fpr = cfg.false_positive_rate.get(s.kind, cfg.default_false_positive_rate)
    pers = min(1.0, 0.5 + 0.5 * (s.persistence - 1) / max(1, cfg.persistence_bars - 1))
    age = (now - s.known_at).total_seconds()
    fresh = 1.0 - 0.5 * min(1.0, age / cfg.max_signal_age_s)
    liq = 0.5 if "LOW_LIQUIDITY" in s.flags else 1.0
    return (
        min(abs(s.strength) / cfg.z_threshold, 3.0) * s.reliability * (1 - fpr) * pers * fresh * liq
    )


def assess(signals: Sequence[Signal], now: datetime, cfg: PreNewsConfig) -> Assessment:
    us = usable(signals, now, cfg)
    reasons: list[str] = []
    official = [s for s in us if s.official]
    best: dict[str, GroupEvidence] = {}
    for s in us:
        if s.official:
            continue
        ev = _evidence(s, now, cfg)
        g = best.get(s.independence_group)
        if g is None or ev > g.evidence:
            best[s.independence_group] = GroupEvidence(s.independence_group, s.family, s, ev)
    groups = tuple(sorted(best.values(), key=lambda g: -g.evidence))
    fams = sorted({g.family.value for g in groups})
    total = sum(g.evidence for g in groups)
    dropped = len([s for s in us if not s.official]) - len(groups)
    if dropped:
        reasons.append(
            f"{dropped} correlated signal(s) not counted again (same independence group)"
        )
    if official:
        reasons.append(
            f"official confirmation: {official[0].evidence[:120]} ({official[0].source})"
        )
        return Assessment(
            AlertLevel.VERIFIED_MAJOR_EVENT, total, groups, tuple(reasons), tuple(fams)
        )
    if not groups:
        return Assessment(AlertLevel.NORMAL, 0.0, (), ("no usable anomaly",), ())
    if len(fams) == 1:
        reasons.append(f"single family ({fams[0]}): not corroborated by another source type")
        return Assessment(AlertLevel.SINGLE_SOURCE, total, groups, tuple(reasons), tuple(fams))
    if total < cfg.level2_evidence:
        reasons.append(f"evidence {total:.2f} < {cfg.level2_evidence} (weighted for reliability, "
                       "false-positive rate, persistence and freshness)")  # fmt: skip
        return Assessment(AlertLevel.SINGLE_SOURCE, total, groups, tuple(reasons), tuple(fams))
    reasons.append(f"{len(groups)} independent groups from {len(fams)} families, evidence "
                   f"{total:.2f}")  # fmt: skip
    market_conf = any(g.family in (Family.CROSS_ASSET, Family.STOCK) for g in groups)
    severe = any(s.category in cfg.high_severity_categories for s in us)
    persistent = max(g.signal.persistence for g in groups) >= cfg.level3_min_persistence
    if market_conf and severe and persistent and total >= cfg.level3_evidence:
        reasons.append("cross-market confirmation, high-severity category, persistent signals")
        return Assessment(AlertLevel.HIGH_IMPACT_POTENTIAL, total, groups, tuple(reasons),
                          tuple(fams))  # fmt: skip
    missing = [n for n, ok in (("cross-market confirmation", market_conf),
                               ("high-severity category", severe), ("persistence", persistent),
                               (f"evidence >= {cfg.level3_evidence}",
                                total >= cfg.level3_evidence)) if not ok]  # fmt: skip
    reasons.append("not Level 3: missing " + ", ".join(missing))
    return Assessment(AlertLevel.CORRELATED, total, groups, tuple(reasons), tuple(fams))
