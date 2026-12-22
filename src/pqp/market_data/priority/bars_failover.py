"""R10-2: daily-bar source failover and cross-validation (pure; rule `bars-failover-v1`).

Every candidate is one source's series in ONE adjustment basis. Selection:
1. only candidates whose basis equals the requested basis are eligible - a different basis is
   never used as a fallback and never spliced (raw vs split vs split+dividend differ by design);
2. eligible candidates are ranked by configured priority; a candidate is skipped when its
   status is not LIVE, when it is stale (newest bar older than `max_age`), or empty;
3. the first remaining candidate is PRIMARY; the reason every higher-priority source was
   skipped is recorded (failover is visible, never silent);
4. overlapping bars of every other eligible LIVE source are compared with the primary: the
   median / max absolute relative close difference and the share of bars beyond `tolerance`.
Prices are normalised to `PRICE_DECIMALS` decimals for comparison only (values are not altered).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

RULE_VERSION = "bars-failover-v1"
PRICE_DECIMALS = 4
STATUSES = ("LIVE", "STALE", "ERROR", "RATE_LIMITED", "BLOCKED_CREDENTIALS",
            "BLOCKED_PLAN_LIMITATION", "NOT_CONFIGURED")  # fmt: skip


@dataclass(frozen=True, slots=True)
class Candidate:
    source: str
    basis: str  # NONE / SPLIT / SPLIT_DIVIDEND
    status: str  # one of STATUSES (as reported by the provider's own check)
    closes: Mapping[datetime, float]  # bar start (UTC) -> close
    priority: int = 100  # lower = preferred (configuration)
    detail: str = ""


@dataclass(frozen=True, slots=True)
class CrossCheck:
    source: str
    overlap: int
    median_rel_diff: float | None
    max_rel_diff: float | None
    share_beyond_tolerance: float | None
    agrees: bool | None  # None: no overlap


@dataclass(frozen=True, slots=True)
class Selection:
    rule_version: str
    basis: str
    primary: str | None
    skipped: tuple[tuple[str, str], ...]  # (source, reason) in priority order
    checks: tuple[CrossCheck, ...]
    flags: tuple[str, ...] = field(default=())


def _rel(a: float, b: float) -> float:
    a, b = round(a, PRICE_DECIMALS), round(b, PRICE_DECIMALS)
    return abs(a - b) / abs(b) if b else float("inf")


def select(
    candidates: Sequence[Candidate], basis: str, now: datetime,
    max_age: timedelta = timedelta(days=4), tolerance: float = 0.005,
) -> Selection:  # fmt: skip
    skipped: list[tuple[str, str]] = []
    eligible: list[Candidate] = []
    for c in sorted(candidates, key=lambda x: (x.priority, x.source)):
        if c.basis != basis:
            skipped.append((c.source, f"BASIS_MISMATCH:{c.basis}"))
        elif c.status != "LIVE":
            skipped.append((c.source, c.status))
        elif not c.closes:
            skipped.append((c.source, "EMPTY"))
        elif now - max(c.closes) > max_age:
            skipped.append((c.source, "STALE"))
        else:
            eligible.append(c)
    if not eligible:
        return Selection(RULE_VERSION, basis, None, tuple(skipped), (), ("NO_ELIGIBLE_SOURCE",))
    primary, others = eligible[0], eligible[1:]
    checks = []
    flags = []
    by_src = {c.source: c for c in candidates}
    if any(by_src[src].priority < primary.priority for src, _ in skipped):
        flags.append("FAILOVER")  # a preferred source was skipped (reasons in `skipped`)
    for o in others:
        common = sorted(set(primary.closes) & set(o.closes))
        if not common:
            checks.append(CrossCheck(o.source, 0, None, None, None, None))
            continue
        diffs = sorted(_rel(o.closes[t], primary.closes[t]) for t in common)
        med = diffs[len(diffs) // 2]
        beyond = sum(d > tolerance for d in diffs) / len(diffs)
        agrees = med <= tolerance and beyond <= 0.05
        checks.append(CrossCheck(o.source, len(common), med, diffs[-1], beyond, agrees))
        if not agrees:
            flags.append(f"CROSS_SOURCE_DISAGREEMENT:{o.source}")
    if not others:
        flags.append("SINGLE_SOURCE_UNVERIFIED")
    return Selection(RULE_VERSION, basis, primary.source, tuple(skipped), tuple(checks),
                     tuple(flags))  # fmt: skip
