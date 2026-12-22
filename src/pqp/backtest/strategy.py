"""Configurable strategies (Phase 7, UNVALIDATED).

A strategy is data: entry rules (each one signal against a threshold, ALL must pass - a gate,
never an average), an optional ranking signal, a position cap and a rebalance interval. Signals
stay independent (Momentum, Entry Safety, Regime, Valuation are separate names); there is
deliberately no "average all scores" combinator. Single-factor tests are strategies with one
rule. Every spec has a version and a fingerprint over its full content.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from pqp.backtest.types import CALIBRATION, check_finite

OPS = (">=", ">", "<=", "<")


@dataclass(frozen=True, slots=True)
class Rule:
    signal: str
    op: str
    threshold: float

    def __post_init__(self) -> None:
        if self.op not in OPS:
            raise ValueError(f"unknown operator {self.op!r}")
        check_finite(f"Rule {self.signal} threshold", self.threshold)

    def passes(self, value: float) -> bool:
        t = self.threshold
        return {">=": value >= t, ">": value > t, "<=": value <= t, "<": value < t}[self.op]


@dataclass(frozen=True, slots=True)
class StrategySpec:
    strategy_id: str
    version: str
    rules: tuple[Rule, ...]
    rank_by: str | None = None  # signal used to rank eligible names (descending)
    max_positions: int = 10
    rebalance_every: int = 21  # sessions between decisions
    allow_unverified: bool = False  # e.g. Phase 6 valuation signals (default DISABLED)
    allow_incomplete_pit: bool = False  # published-only signals (default: known_at required)
    params: Mapping[str, object] = field(default_factory=dict)
    calibration: str = CALIBRATION

    def __post_init__(self) -> None:
        if not self.rules and self.rank_by is None:
            raise ValueError("a strategy needs at least one rule or a ranking signal")
        for k in ("max_positions", "rebalance_every"):  # R7-08: 2.5 / True are not counts
            v = getattr(self, k)
            if not isinstance(v, int) or isinstance(v, bool):
                raise ValueError(f"StrategySpec.{k} must be an int")
        if self.max_positions < 1 or self.rebalance_every < 1:
            raise ValueError("max_positions and rebalance_every must be >= 1")
        for k in ("allow_unverified", "allow_incomplete_pit"):  # "false" must not enable (T-18)
            if not isinstance(getattr(self, k), bool):
                raise ValueError(f"StrategySpec.{k} must be a bool")
        object.__setattr__(self, "params", MappingProxyType(dict(self.params)))

    def signals(self) -> tuple[str, ...]:
        names = [r.signal for r in self.rules] + ([self.rank_by] if self.rank_by else [])
        return tuple(dict.fromkeys(names))

    def snapshot(self) -> dict[str, object]:
        return {
            "strategy_id": self.strategy_id, "version": self.version,
            "rules": [[r.signal, r.op, r.threshold] for r in self.rules],
            "rank_by": self.rank_by, "max_positions": self.max_positions,
            "rebalance_every": self.rebalance_every, "allow_unverified": self.allow_unverified,
            "allow_incomplete_pit": self.allow_incomplete_pit,
            "params": {k: repr(v) for k, v in sorted(self.params.items())},
            "calibration": self.calibration,
        }  # fmt: skip

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.snapshot(), sort_keys=True).encode()).hexdigest()
