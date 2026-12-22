"""News & Event Intelligence (Phase 5 addendum, `news-v1`, RULE-BASED, UNVALIDATED).

Input: `NewsItem`s handed in by the caller. No news source is connected - a real feed is
BLOCKED pending authorization; tests use synthetic items. The method is deliberately simple
and transparent (keyword dictionaries + an entity alias table), not machine learning:
* event categories (macro, central bank, policy, economic data, geopolitics, regulation,
  earnings, guidance, orders, customers, financing, debt, cash flow, management, and the AI
  supply chain: AI capex, semiconductors, memory, optical, cloud);
* entities from an alias table supplied by the caller (company, sector, index, macro factor);
* direction (BULLISH / BEARISH / MIXED / UNCLEAR) and magnitude (0..1) from cue words;
* evidence type: CONFIRMED_FACT (primary source), ANALYST_OPINION, MEDIA_REPORT, or
  MODEL_INFERENCE - a report is never upgraded to a fact;
* de-duplication into EVENT CLUSTERS: the same event seen again adds a source and bumps the
  revision instead of creating a new event (no repeated alarms);
* Bull / Bear case per cluster: supporting items, counter-evidence (opposite direction on the
  same entities) and mitigating items. "No counter-evidence found" means none in the items
  available, never that none exists.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

VERSION = "news-v1"

CATEGORIES: Mapping[str, tuple[str, ...]] = {
    "CENTRAL_BANK": ("federal reserve", "fed ", "fomc", "rate hike", "rate cut", "powell", "ecb",
                     "boj", "central bank", "quantitative tightening"),
    "ECONOMIC_DATA": ("cpi", "inflation", "payrolls", "jobs report", "unemployment", "gdp",
                      "pmi", "retail sales"),
    "POLICY": ("tariff", "stimulus", "fiscal", "executive order", "budget", "tax"),
    "GEOPOLITICAL": ("war", "sanction", "conflict", "missile", "invasion", "election"),
    "REGULATORY": ("antitrust", "regulator", "probe", "investigation", "export control", "ban",
                   "fine", "lawsuit", "sec charges"),
    "EARNINGS": ("earnings", "quarterly results", "eps", "revenue", "beat", "miss"),
    "GUIDANCE": ("guidance", "outlook", "forecast", "raises full-year", "cuts full-year"),
    "ORDERS": ("order", "backlog", "contract win", "bookings"),
    "CUSTOMER": ("customer", "client loss", "key account"),
    "FINANCING": ("offering", "share sale", "convertible", "dilution", "capital raise"),
    "DEBT": ("debt", "default", "downgrade to junk", "credit rating", "covenant", "refinanc"),
    "CASH_FLOW": ("cash flow", "cash burn", "free cash flow"),
    "MANAGEMENT": ("ceo", "cfo", "resign", "steps down", "appointed", "management change"),
    "AI_CAPEX": ("ai capex", "capital expenditure", "capex", "data center spending",
                 "ai infrastructure"),
    "SEMICONDUCTOR": ("semiconductor", "chip", "gpu", "foundry", "wafer"),
    "MEMORY": ("memory", "dram", "nand", "hbm"),
    "OPTICAL": ("optical", "transceiver", "photonics", "800g", "1.6t"),
    "CLOUD": ("cloud", "hyperscaler", "aws", "azure", "google cloud"),
}  # fmt: skip
MACRO = frozenset({"CENTRAL_BANK", "ECONOMIC_DATA", "POLICY", "GEOPOLITICAL", "REGULATORY"})
BULLISH_CUES = ("beat", "beats", "raises", "raise", "record", "surge", "soar", "upgrade",
                "approval", "wins", "win", "strong demand", "accelerat", "rate cut", "expands",
                "above expectations", "increase capex", "boosts")  # fmt: skip
BEARISH_CUES = ("miss", "misses", "cut", "cuts", "lower", "plunge", "slump", "downgrade",
                "probe", "investigation", "ban", "delay", "default", "resign", "weak demand",
                "below expectations", "rate hike", "slows", "reduce capex", "lawsuit", "fraud",
                "warning", "recall", "loss", "sanction")  # fmt: skip
STRONG_CUES = ("plunge", "record", "default", "fraud", "ban", "collapse", "surge", "soar",
               "bankruptcy", "halt")  # fmt: skip
MITIGATING_CUES = ("already priced", "temporary", "one-time", "reaffirm", "offset by",
                   "partially offset", "limited impact")  # fmt: skip
OPINION_CUES = ("analyst", "price target", "upgrade", "downgrade", "rates the stock",
                "initiates coverage", "says the stock")  # fmt: skip


@dataclass(frozen=True, slots=True)
class NewsItem:
    source: str  # publisher / origin, e.g. "company-press-release", "sec-filing", "newswire"
    url: str
    title: str
    body: str
    published_at: datetime
    fetched_at: datetime
    source_kind: str = "MEDIA"  # PRIMARY (issuer / regulator / agency) / MEDIA / ANALYST
    reliability: float = 0.6  # caller's prior on the source (0..1)


@dataclass(frozen=True, slots=True)
class ClassifiedItem:
    item: NewsItem
    categories: tuple[str, ...]
    entities: tuple[str, ...]
    direction: str
    magnitude: float
    evidence_type: str
    mitigating: bool
    fingerprint: str


@dataclass(frozen=True, slots=True)
class EventCluster:
    event_id: str
    key: str
    categories: tuple[str, ...]
    entities: tuple[str, ...]
    direction: str
    magnitude: float
    evidence_type: str  # the strongest evidence in the cluster
    first_published: datetime
    last_updated: datetime
    revision: int
    items: tuple[ClassifiedItem, ...]
    sources: tuple[str, ...]

    @property
    def scope(self) -> str:
        return "MACRO" if set(self.categories) & MACRO else "COMPANY_OR_INDUSTRY"


@dataclass(frozen=True, slots=True)
class CaseReview:
    """Bull / Bear case for one event cluster."""

    event_id: str
    thesis_direction: str
    supporting: tuple[str, ...]
    counter_evidence: tuple[str, ...]
    mitigating: tuple[str, ...]
    note: str


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", text.lower())


SUFFIX = r"(?:s|es|ed|d|ing|ion|ation|e)?"  # inflections of a cue stem


def _pattern(cue: str) -> str:
    return rf"(?<![a-z0-9]){re.escape(_norm(cue).strip())}{SUFFIX}(?![a-z0-9])"


def _has(text: str, cue: str) -> bool:
    """Whole-word (or inflected stem) match: 'ban' never matches inside 'bank'."""
    return re.search(_pattern(cue), text) is not None


def _spans(text: str, cues: Sequence[str]) -> list[tuple[int, int]]:
    return [m.span() for c in cues for m in re.finditer(_pattern(c), text)]


def _count(own: list[tuple[int, int]], other: list[tuple[int, int]]) -> int:
    """Distinct cue occurrences: overlapping matches ('raise' / 'raises') count once, and a
    match inside a longer opposite phrase ('cut' inside 'rate cut') does not count."""
    keep = [a for a in own if not any(b[0] <= a[0] and a[1] <= b[1] and b[1] - b[0] > a[1] - a[0]
                                      for b in other)]  # fmt: skip
    merged: list[tuple[int, int]] = []
    for a in sorted(keep):
        if merged and a[0] < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], a[1]))
        else:
            merged.append(a)
    return len(merged)


def classify(item: NewsItem, aliases: Mapping[str, Sequence[str]]) -> ClassifiedItem:
    """`aliases`: entity -> names, e.g. {"NVDA": ["nvidia"], "SECTOR:SEMIS": ["chipmaker"]}."""
    text = f" {_norm(item.title)} {_norm(item.body)} "
    cats = tuple(sorted(c for c, cues in CATEGORIES.items() if any(_has(text, k) for k in cues)))
    ents = tuple(sorted(e for e, names in aliases.items()
                        if any(_has(text, _norm(n)) for n in (e, *names))))  # fmt: skip
    bull_spans, bear_spans = _spans(text, BULLISH_CUES), _spans(text, BEARISH_CUES)
    bull, bear = _count(bull_spans, bear_spans), _count(bear_spans, bull_spans)
    if bull and bear:
        direction = "BULLISH" if bull >= 2 * bear else "BEARISH" if bear >= 2 * bull else "MIXED"
    else:
        direction = "BULLISH" if bull else "BEARISH" if bear else "UNCLEAR"
    numbers = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s?%", item.title + " " + item.body)]
    magnitude = min(1.0, 0.3 + 0.2 * (bull + bear) + 0.3 * any(_has(text, c) for c in STRONG_CUES)
                    + (0.2 if numbers and max(numbers) >= 10 else 0.0))  # fmt: skip
    if direction == "UNCLEAR":
        magnitude = min(magnitude, 0.3)
    if item.source_kind == "PRIMARY":
        evidence = "CONFIRMED_FACT"
    elif item.source_kind == "ANALYST" or any(_has(text, c) for c in OPINION_CUES):
        evidence = "ANALYST_OPINION"
    else:
        evidence = "MEDIA_REPORT"
    mitigating = any(_has(text, c) for c in MITIGATING_CUES)
    stem = " ".join(sorted(set(_norm(item.title).split()) - {"the", "a", "of", "to", "in", "on"}))
    fp = hashlib.sha256(f"{stem}|{','.join(ents)}".encode()).hexdigest()[:16]
    return ClassifiedItem(item, cats, ents, direction, round(magnitude, 3), evidence, mitigating,
                          fp)  # fmt: skip


EVIDENCE_RANK = {"CONFIRMED_FACT": 3, "ANALYST_OPINION": 2, "MEDIA_REPORT": 1,
                 "MODEL_INFERENCE": 0}  # fmt: skip


@dataclass
class EventBook:
    """Clusters items into events. Same entities + overlapping category + same direction
    within `window` = the same event (a new item updates it). Exact repeats (same URL or same
    title fingerprint) are dropped as duplicates and counted."""

    window: timedelta = timedelta(days=3)
    clusters: dict[str, EventCluster] = field(default_factory=dict)
    duplicates: int = 0
    _urls: set[str] = field(default_factory=set)
    _fingerprints: set[str] = field(default_factory=set)

    def add(self, c: ClassifiedItem) -> tuple[EventCluster, str]:
        """Returns (cluster, outcome) with outcome NEW / UPDATED / DUPLICATE."""
        if c.item.url in self._urls or c.fingerprint in self._fingerprints:
            self.duplicates += 1
            match = next((k for k in self.clusters.values()
                          if any(i.fingerprint == c.fingerprint or i.item.url == c.item.url
                                 for i in k.items)), None)  # fmt: skip
            assert match is not None
            return match, "DUPLICATE"
        self._urls.add(c.item.url)
        self._fingerprints.add(c.fingerprint)
        for cl in self.clusters.values():
            same = (set(cl.entities) == set(c.entities) and set(cl.categories) & set(c.categories)
                    and cl.direction == c.direction
                    and abs(c.item.published_at - cl.last_updated) <= self.window)  # fmt: skip
            if same:
                items = (*cl.items, c)
                best = max(items, key=lambda i: EVIDENCE_RANK[i.evidence_type])
                updated = replace(cl, revision=cl.revision + 1, items=items,
                                  # R5-08: an older item moves first_published back
                                  first_published=min(cl.first_published, c.item.published_at),
                                  last_updated=max(cl.last_updated, c.item.published_at),
                                  magnitude=max(cl.magnitude, c.magnitude),
                                  evidence_type=best.evidence_type,
                                  categories=tuple(sorted({*cl.categories, *c.categories})),
                                  sources=tuple(sorted({*cl.sources, c.item.source})))  # fmt: skip
                self.clusters[cl.event_id] = updated
                return updated, "UPDATED"
        key = f"{','.join(c.entities)}|{','.join(c.categories)}|{c.direction}"
        seed = f"{key}|{c.item.published_at.isoformat()}"
        event_id = hashlib.sha256(seed.encode()).hexdigest()[:12]
        cluster = EventCluster(event_id, key, c.categories, c.entities, c.direction, c.magnitude,
                               c.evidence_type, c.item.published_at, c.item.published_at, 1, (c,),
                               (c.item.source,))  # fmt: skip
        self.clusters[event_id] = cluster
        return cluster, "NEW"

    def add_all(self, items: Iterable[ClassifiedItem]) -> list[tuple[EventCluster, str]]:
        return [self.add(i) for i in sorted(items, key=lambda x: x.item.published_at)]


def case_review(cluster: EventCluster, others: Sequence[EventCluster]) -> CaseReview:
    """Bull / Bear case: what supports the cluster's direction, what contradicts it on the
    same entities, and what mitigates it."""
    opposite = {"BULLISH": "BEARISH", "BEARISH": "BULLISH"}.get(cluster.direction)
    counter = [f"{o.direction} {o.key} ({o.evidence_type}, rev {o.revision})" for o in others
               if o.event_id != cluster.event_id and opposite and o.direction == opposite
               and set(o.entities) & set(cluster.entities)]  # fmt: skip
    supporting = [f"{i.item.source}: {i.item.title} [{i.evidence_type}]" for i in cluster.items]
    mitigating = [f"{i.item.source}: {i.item.title}" for i in cluster.items if i.mitigating]
    if counter:
        note = "counter-evidence present: weigh both cases"
    else:
        note = (
            "no counter-evidence found in the available items (absence of evidence is not "
            "evidence of absence)"
        )
    if cluster.evidence_type != "CONFIRMED_FACT":
        note += "; not confirmed by a primary source"
    return CaseReview(cluster.event_id, cluster.direction, tuple(supporting), tuple(counter),
                      tuple(mitigating), note)  # fmt: skip
