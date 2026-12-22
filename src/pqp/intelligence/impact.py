"""Event-to-Market / Event-to-Stock impact graph (Phase 5 addendum, `impact-v1`).

A directed graph of economic relationships (edge sign, typical lag, confidence). Propagating
an event yields IMPACT PATHS - hypotheses, never predictions: a supply-chain link does not
mean the share prices must move together. Each path records the source, the direct and
indirect entities, the route, the expected direction (product of edge signs), the horizon
(sum of lags), a confidence that decays along the route, and - when the caller passes the
returns observed since the event - whether the price reaction so far is consistent,
inconsistent or not yet observable. Unverified assumptions stay listed on the path.

`EXAMPLE_GRAPH` is an illustrative, UNVALIDATED default (two chains from the requirements);
real use should supply a reviewed graph.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite

VERSION = "impact-v1"


@dataclass(frozen=True, slots=True)
class Edge:
    source: str
    target: str
    relation: str  # e.g. RAISES, LOWERS_VALUE_OF, DEMAND_FOR, DRIVES
    sign: int  # +1 same direction, -1 opposite direction
    lag_days: tuple[int, int]  # typical horizon range
    confidence: float  # prior that the link transmits (0..1)
    assumption: str


@dataclass(frozen=True, slots=True)
class ImpactPath:
    source: str
    route: tuple[str, ...]  # source -> ... -> affected entity
    relations: tuple[str, ...]
    affected: str
    depth: int  # 1 = direct
    expected_direction: str  # UP / DOWN
    horizon_days: tuple[int, int]
    confidence: float
    assumptions: tuple[str, ...]
    observed_reaction: str  # CONSISTENT / INCONSISTENT / NOT_YET_OBSERVED / NO_PRICE_DATA
    status: str = "HYPOTHESIS"


@dataclass(frozen=True, slots=True)
class ImpactGraph:
    edges: tuple[Edge, ...]

    def out(self, node: str) -> list[Edge]:
        return [e for e in self.edges if e.source == node]

    def propagate(
        self,
        source: str,
        direction: int,
        max_depth: int = 4,
        min_confidence: float = 0.15,
        observed_returns: Mapping[str, float] | None = None,
        reaction_threshold: float = 0.01,
    ) -> list[ImpactPath]:
        """All simple paths from `source` (event direction +1 up / -1 down)."""
        if direction not in (1, -1):
            raise ValueError("direction must be +1 or -1")
        out: list[ImpactPath] = []

        def reaction(target: str, expected: str) -> str:
            if observed_returns is None or target not in observed_returns:
                return "NO_PRICE_DATA"
            r = observed_returns[target]
            if not isfinite(r):  # R5-08: a NaN / inf return is no price data, not INCONSISTENT
                return "NO_PRICE_DATA"
            if abs(r) < reaction_threshold:
                return "NOT_YET_OBSERVED"
            return "CONSISTENT" if (r > 0) == (expected == "UP") else "INCONSISTENT"

        def walk(node: str, route: list[str], rels: list[str], sign: int, lo: int, hi: int,
                 conf: float, assumptions: list[str]) -> None:  # fmt: skip
            if len(route) - 1 >= max_depth:
                return
            for e in self.out(node):
                if e.target in route:
                    continue  # no cycles
                c = conf * e.confidence
                if c < min_confidence:
                    continue
                s = sign * e.sign
                new_route, new_rels = [*route, e.target], [*rels, e.relation]
                new_assumptions = [*assumptions, e.assumption]
                expected = "UP" if s * direction > 0 else "DOWN"
                lo2, hi2 = lo + e.lag_days[0], hi + e.lag_days[1]
                seen = reaction(e.target, expected)
                out.append(ImpactPath(source, tuple(new_route), tuple(new_rels), e.target,
                                      len(new_route) - 1, expected, (lo2, hi2), round(c, 4),
                                      tuple(new_assumptions), seen))  # fmt: skip
                walk(e.target, new_route, new_rels, s, lo2, hi2, c, new_assumptions)

        walk(source, [source], [], 1, 0, 0, 1.0, [])
        return sorted(out, key=lambda p: (-p.confidence, p.depth, p.affected))


def describe(path: ImpactPath) -> str:
    return (f"{' -> '.join(path.route)} | expected {path.expected_direction} in "
            f"{path.horizon_days[0]}-{path.horizon_days[1]}d | conf {path.confidence} | "
            f"reaction {path.observed_reaction} | {path.status}")  # fmt: skip


def _e(s: str, t: str, rel: str, sign: int, lag: tuple[int, int], conf: float, why: str) -> Edge:
    return Edge(s, t, rel, sign, lag, conf, why)


EXAMPLE_GRAPH = ImpactGraph((
    _e("FED_POLICY_TIGHTENING", "RATE_EXPECTATIONS", "RAISES", 1, (0, 5), 0.9,
       "markets reprice policy-rate expectations"),
    _e("RATE_EXPECTATIONS", "DISCOUNT_RATE", "RAISES", 1, (0, 10), 0.8,
       "higher expected rates raise discount rates"),
    _e("DISCOUNT_RATE", "HIGH_VALUATION_TECH", "LOWERS_VALUE_OF", -1, (1, 30), 0.6,
       "long-duration cash flows are the most rate-sensitive"),
    _e("AI_CAPEX", "CLOUD_CAPEX", "DRIVES", 1, (30, 180), 0.7,
       "hyperscaler budgets follow AI demand"),
    _e("CLOUD_CAPEX", "GPU_SUPPLIERS", "DEMAND_FOR", 1, (30, 120), 0.7, "GPUs are the main spend"),
    _e("CLOUD_CAPEX", "MEMORY_SUPPLIERS", "DEMAND_FOR", 1, (30, 180), 0.6, "HBM / DRAM demand"),
    _e("CLOUD_CAPEX", "OPTICAL_SUPPLIERS", "DEMAND_FOR", 1, (60, 180), 0.6,
       "data-center interconnect"),
    _e("CLOUD_CAPEX", "DATA_CENTER_INFRA", "DEMAND_FOR", 1, (60, 365), 0.6,
       "power, cooling and buildings"),
))  # fmt: skip


def paths_for(graph: ImpactGraph, sources: Sequence[str], direction: int) -> list[ImpactPath]:
    out: list[ImpactPath] = []
    for s in sources:
        out.extend(graph.propagate(s, direction))
    return out
