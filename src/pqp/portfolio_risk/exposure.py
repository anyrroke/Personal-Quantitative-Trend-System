"""Module 2 - exposure analysis (`exposure-v1`).

Classification is DATA (config/portfolio_taxonomy.yaml): every symbol has a sector, industry,
country, asset class, style and currency (one value each) and any number of THEME tags
(Semiconductor, AI Infrastructure, ...). Every entry records its source, version and update date.
An unclassified symbol goes to "UNCLASSIFIED" - it is never guessed.

Per dimension and group g (exposure e_i = signed delta-equivalent weight, mv_i = market value
weight; options count by delta exposure, never by premium):
    capital weight  = sum_{i in g} mv_i            (what the money is in)
    gross exposure  = sum_{i in g} |e_i|
    net exposure    = sum_{i in g} e_i
    risk contrib.   = sum_{i in g} RC_i            (RC from the risk engine; groups add up to 1)
Single-label dimensions partition the book, so their groups add up to the total. THEMES are
multi-label: a symbol counts FULLY in every theme it carries, so theme rows overlap and are
NEVER added up to a total (the report says so and shows the overlap).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pqp.portfolio_risk.common import RiskError

VERSION = "exposure-v1"
DIMENSIONS = ("sector", "industry", "country", "asset_class", "style", "currency")
UNCLASSIFIED = "UNCLASSIFIED"


@dataclass(frozen=True)
class Classification:
    symbol: str
    sector: str = UNCLASSIFIED
    industry: str = UNCLASSIFIED
    country: str = UNCLASSIFIED
    asset_class: str = UNCLASSIFIED
    style: str = UNCLASSIFIED
    currency: str = "USD"
    themes: tuple[str, ...] = ()
    source: str = "config/portfolio_taxonomy.yaml"
    updated: str = ""

    def get(self, dim: str) -> str:
        return str(getattr(self, dim))


@dataclass(frozen=True)
class Taxonomy:
    version: str
    entries: Mapping[str, Classification] = field(default_factory=dict)
    source: str = "config/portfolio_taxonomy.yaml"

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any], source: str = "config") -> Taxonomy:
        version = str(m.get("version") or "")
        if not version:
            raise RiskError("taxonomy needs a version")
        default_updated = str(m.get("updated", ""))
        out: dict[str, Classification] = {}
        for sym, e in (m.get("symbols") or {}).items():
            if not isinstance(e, Mapping):
                raise RiskError(f"taxonomy entry {sym} must be a mapping")
            themes = e.get("themes") or []
            if not isinstance(themes, list):
                raise RiskError(f"{sym}: themes must be a list")
            s = str(sym).upper()
            if s in out:
                raise RiskError(f"duplicate taxonomy entry {s}")
            out[s] = Classification(
                s, **{d: str(e.get(d, UNCLASSIFIED if d != "currency" else "USD"))
                      for d in DIMENSIONS},
                themes=tuple(str(t) for t in themes),
                source=str(e.get("source", source)),
                updated=str(e.get("updated", default_updated)),
            )  # fmt: skip
        return cls(version, out, source)

    def of(self, symbol: str) -> Classification:
        return self.entries.get(symbol.upper()) or Classification(
            symbol.upper(), source="NOT_CLASSIFIED"
        )

    def members(self, dim: str, group: str) -> list[str]:
        if dim == "theme":
            return sorted(s for s, c in self.entries.items() if group in c.themes)
        return sorted(s for s, c in self.entries.items() if c.get(dim) == group)


def _add(row: dict[str, Any], mv: float | None, e: float, rc: float | None, sym: str) -> None:
    row["capital_weight"] += mv or 0.0
    row["gross"] += abs(e)
    row["net"] += e
    if rc is not None:
        row["risk_contribution"] = (row["risk_contribution"] or 0.0) + rc
    row["members"].append(sym)


def analyse(
    market_weights: Mapping[str, float],
    exposures: Mapping[str, float],
    taxonomy: Taxonomy,
    rc: Mapping[str, float] | None = None,
    betas: Mapping[str, float | None] | None = None,
    rate_sensitivity: Mapping[str, float | None] | None = None,
) -> dict[str, Any]:
    """`market_weights`: market value / NAV per position symbol (options by premium);
    `exposures`: delta-equivalent exposure per UNDERLYING symbol (the risk view)."""
    rc = rc or {}
    syms = sorted(set(exposures) | set(market_weights))
    dims: dict[str, list[dict[str, Any]]] = {}
    for dim in (*DIMENSIONS, "theme"):
        groups: dict[str, dict[str, Any]] = {}
        for s in syms:
            c = taxonomy.of(s)
            labels = (list(c.themes) or [UNCLASSIFIED]) if dim == "theme" else [c.get(dim)]
            for g in labels:
                row = groups.setdefault(g, {"group": g, "capital_weight": 0.0, "gross": 0.0,
                                            "net": 0.0, "risk_contribution": None,
                                            "members": []})  # fmt: skip
                _add(row, market_weights.get(s), exposures.get(s, 0.0), rc.get(s), s)
        dims[dim] = sorted(groups.values(), key=lambda r: -r["gross"])
    beta_exp = None
    if betas:
        known = {s: b for s, b in betas.items() if b is not None and s in exposures}
        beta_exp = sum(exposures[s] * b for s, b in known.items()) if known else None
    rate = None
    if rate_sensitivity:
        known_r = {s: v for s, v in rate_sensitivity.items() if v is not None and s in exposures}
        rate = sum(exposures[s] * v for s, v in known_r.items()) if known_r else None
    sources = sorted({taxonomy.of(s).source for s in syms})
    return {
        "version": VERSION,
        "taxonomy_version": taxonomy.version,
        "dimensions": dims,
        "theme_note": "themes are multi-label: a symbol counts fully in each of its themes, so "
                      "theme rows overlap and must not be added up",
        "theme_overlap": {s: list(taxonomy.of(s).themes) for s in syms
                          if len(taxonomy.of(s).themes) > 1},
        "unclassified": [s for s in syms if taxonomy.of(s).source == "NOT_CLASSIFIED"],
        "market_beta_exposure": beta_exp,
        "rate_sensitivity_per_100bp": rate,
        "rate_formula": "sum_i e_i b_i, b_i = regression of r_i on the 10Y yield change, per "
                        "+100 bp (portfolio fractional return)",
        "classification_sources": sources,
        "classification": {s: {"sector": taxonomy.of(s).sector,
                               "themes": list(taxonomy.of(s).themes),
                               "source": taxonomy.of(s).source,
                               "updated": taxonomy.of(s).updated} for s in syms},
    }  # fmt: skip


def group_weights(exposures: Mapping[str, float], taxonomy: Taxonomy, dim: str
                  ) -> dict[str, list[str]]:  # fmt: skip
    """group -> member symbols present in `exposures` (themes overlap)."""
    out: dict[str, list[str]] = {}
    for s in exposures:
        c = taxonomy.of(s)
        labels: Sequence[str] = (c.themes or (UNCLASSIFIED,)) if dim == "theme" else (c.get(dim),)
        for g in labels:
            out.setdefault(g, []).append(s)
    return out
