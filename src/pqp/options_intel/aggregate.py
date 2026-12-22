"""Group aggregation without duplicate exposure, and deterministic answers to the eight market
questions.

Exposure rules (no double counting):
* an INDEX CLUSTER = an index + the ETFs that TRACK it (registry relations) counts once: its
  most liquid member with data is the representative, the others are cross-checks;
* STOCK groups (US equity breadth, sectors) contain single stocks only - index / ETF options
  are never averaged together with their constituents;
* weightings are reported side by side (equal / liquidity = option open interest / market
  cap) and never substitute for one another; a member without a weight is excluded from that
  weighting and listed.
Sector / industry come from the provider profile (e.g. FMP) - recorded with its source."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

COMPONENT_NAMES = (
    "directional_optimism",
    "volatility_pricing",
    "call_crowding",
    "downside_protection_demand",
    "gamma_fragility",
    "event_premium",
    "tail_risk",
)
INDEX_GROUPS = {
    "sp500": "SPX",
    "nasdaq": "NDX",
    "russell2000": "RUT",
    "dow": "DJI",
    "nasdaq_composite": "COMP",
    "semiconductor_index": "SOX",
}
SECTOR_GROUPS = {
    "technology": ("sector", "Technology"),
    "semiconductor": ("industry", "Semiconductors"),
    "financial": ("sector", "Financial Services"),
    "energy": ("sector", "Energy"),
    "healthcare": ("sector", "Healthcare"),
}


@dataclass(frozen=True)
class Unit:
    """One analysed underlying with its registry / profile attributes."""

    symbol: str
    instrument_id: int
    asset_type: str  # STOCK / ETF / INDEX
    report: Mapping[str, Any]  # UnderlyingReport.as_dict()
    sector: str | None = None
    industry: str | None = None
    classification_source: str | None = None
    tracks: str | None = None  # canonical symbol of the index an ETF tracks
    market_cap: float | None = None

    def score(self, comp: str) -> float | None:
        c = self.report.get("components", {}).get(comp) or {}
        v = c.get("score")
        return float(v) if v is not None else None

    @property
    def liquidity(self) -> float | None:
        v = self.report.get("liquidity_open_interest")
        return float(v) if v else None

    @property
    def available(self) -> bool:
        return self.report.get("status") not in (None, "NOT_AVAILABLE")


@dataclass
class GroupResult:
    group: str
    kind: str  # INDEX_CLUSTER / STOCKS
    members: list[str] = field(default_factory=list)
    status: str = "DATA_UNAVAILABLE"
    components: dict[str, dict[str, Any]] = field(default_factory=dict)
    breadth: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "group": self.group,
            "kind": self.kind,
            "members": self.members,
            "status": self.status,
            "components": self.components,
            "breadth": self.breadth,
            "notes": self.notes,
        }


def _weighted(units: Sequence[Unit], comp: str, weight: str) -> dict[str, Any]:
    vals, excluded = [], []
    for u in units:
        s = u.score(comp)
        if s is None:
            continue
        raw = 1.0 if weight == "equal" else u.liquidity if weight == "liquidity" else u.market_cap
        try:  # vendors may deliver Decimal / int / str - weights are plain floats
            w = float(raw) if raw is not None else 0.0
        except (TypeError, ValueError):
            w = 0.0
        if not w or w <= 0 or w != w:
            excluded.append(u.symbol)
            continue
        vals.append((s, w))
    if not vals:
        return {"value": None, "n": 0, "excluded_no_weight": excluded}
    tot = sum(w for _, w in vals)
    return {
        "value": round(sum(s * w for s, w in vals) / tot, 4),
        "n": len(vals),
        "excluded_no_weight": excluded,
    }


def index_cluster(group: str, index: str, units: Sequence[Unit]) -> GroupResult:
    members = [u for u in units if u.symbol == index or u.tracks == index]
    res = GroupResult(group, "INDEX_CLUSTER", [u.symbol for u in members])
    live = [u for u in members if u.available]
    if not live:
        res.notes.append(f"no options data for {index} or a registered tracking ETF")
        return res
    rep = max(live, key=lambda u: u.liquidity or 0.0)
    res.status = str(rep.report.get("status"))
    res.components = {
        c: {
            "value": rep.score(c),
            "representative": rep.symbol,
            "cross_check": {u.symbol: u.score(c) for u in live if u is not rep},
        }
        for c in COMPONENT_NAMES
    }
    if rep.symbol != index:
        res.notes.append(f"{index} via tracking ETF {rep.symbol} (PROXY_VIA_TRACKING_ETF)")
    return res


def stock_group(
    group: str, units: Sequence[Unit], attr: str | None = None, value: str | None = None
) -> GroupResult:
    stocks = [
        u
        for u in units
        if u.asset_type == "STOCK" and (attr is None or (getattr(u, attr) or "") == value)
    ]
    res = GroupResult(group, "STOCKS", [u.symbol for u in stocks])
    live = [u for u in stocks if u.available]
    if not stocks:
        res.notes.append(
            f"no registered stock with {attr} = {value}" if attr else "no registered stocks"
        )
        return res
    if not live:
        res.notes.append("members registered but no options data")
        return res
    res.status = "OK" if len(live) == len(stocks) else "PARTIAL_DATA"
    res.components = {
        c: {w: _weighted(live, c, w) for w in ("equal", "liquidity", "market_cap")}
        for c in COMPONENT_NAMES
    }
    n = len(live)

    def share(comp: str, thr: float) -> float | None:
        xs = [u.score(comp) for u in live if u.score(comp) is not None]
        return round(sum(x > thr for x in xs if x is not None) / len(xs), 4) if xs else None

    res.breadth = {
        "members_with_data": n,
        "members": len(stocks),
        "share_optimistic": share("directional_optimism", 0.2),
        "share_call_crowded": share("call_crowding", 0.5),
        "share_protection_demand": share("downside_protection_demand", 0.5),
        "share_vol_rich": share("volatility_pricing", 0.3),
        "thresholds": "optimistic > 0.2, crowded > 0.5, protection > 0.5, "
        "vol rich > 0.3 (UNCALIBRATED)",
    }
    if res.status == "PARTIAL_DATA":
        res.notes.append(f"{len(stocks) - n} member(s) without options data")
    return res


def groups(units: Sequence[Unit]) -> dict[str, GroupResult]:
    out = {"us_equity": stock_group("us_equity", units)}
    for g, idx in INDEX_GROUPS.items():
        out[g] = index_cluster(g, idx, units)
    for g, (attr, val) in SECTOR_GROUPS.items():
        out[g] = stock_group(g, units, attr, val)
    return out


def _v(g: GroupResult, comp: str, weight: str = "equal") -> float | None:
    c = g.components.get(comp)
    if not c:
        return None
    x = c.get("value") if g.kind == "INDEX_CLUSTER" else (c.get(weight) or {}).get("value")
    return None if x is None else float(x)


def answers(units: Sequence[Unit], gs: Mapping[str, GroupResult]) -> dict[str, dict[str, Any]]:
    """Deterministic, rule-based answers (UNCALIBRATED thresholds); INSUFFICIENT_DATA when an
    input is missing. Q8 (forward distribution) comes from calibration.py, not from here."""
    us, spx = gs["us_equity"], gs["sp500"]
    out: dict[str, dict[str, Any]] = {}
    opt, crowd = _v(us, "directional_optimism"), _v(us, "call_crowding")
    out["q1_market_overly_optimistic"] = (
        {"answer": "INSUFFICIENT_DATA"}
        if opt is None or crowd is None
        else {
            "answer": "YES" if opt > 0.3 and crowd > 0.3 else "NO",
            "directional_optimism": opt,
            "call_crowding": crowd,
            "rule": "stock-level equal-weight optimism > 0.3 AND call crowding > 0.3",
        }
    )
    crowded = sorted(
        (
            (u.symbol, u.score("call_crowding"))
            for u in units
            if (u.score("call_crowding") or -9) >= 0.5
        ),
        key=lambda x: -(x[1] or 0),
    )
    out["q2_call_crowded_underlyings"] = {
        "answer": [s for s, _ in crowded],
        "scores": dict(crowded),
        "rule": "call_crowding >= 0.5",
    }
    idx_opt = _v(spx, "directional_optimism")
    div = []
    for g in SECTOR_GROUPS:
        so = _v(gs[g], "directional_optimism")
        if so is not None and idx_opt is not None and so * idx_opt < 0 and abs(so - idx_opt) > 0.4:
            div.append({"sector": g, "sector_optimism": so, "sp500_optimism": idx_opt})
    out["q3_sector_flow_divergence"] = (
        {"answer": "INSUFFICIENT_DATA", "reason": "no S&P 500 cluster score"}
        if idx_opt is None
        else {
            "answer": div,
            "rule": "sector optimism opposite in sign to S&P 500 cluster and |difference| > 0.4",
        }
    )
    tail, vp = _v(spx, "tail_risk"), _v(spx, "volatility_pricing")
    out["q4_downside_tail_underpriced"] = (
        {"answer": "INSUFFICIENT_DATA"}
        if tail is None
        else {
            "answer": "YES" if tail < -0.3 and (vp is None or vp < 0) else "NO",
            "tail_risk": tail,
            "volatility_pricing": vp,
            "rule": "S&P 500 cluster tail_risk < -0.3 and volatility pricing not rich",
        }
    )
    rich = sorted(
        (
            (u.symbol, float(m["value"]))
            for u in units
            if (m := (u.report.get("metrics") or {}).get("iv_rv_ratio"))
            and m.get("value") is not None
            and float(m["value"]) > 1.3
        ),
        key=lambda x: -x[1],
    )
    out["q5_iv_well_above_rv"] = {
        "answer": [s for s, _ in rich],
        "iv_rv": dict(rich),
        "rule": "IV30 / RV20 > 1.3",
    }
    share = us.breadth.get("share_optimistic") if us.breadth else None
    out["q6_index_rally_supported_by_single_stocks"] = (
        {"answer": "INSUFFICIENT_DATA"}
        if idx_opt is None or share is None
        else {
            "answer": "NOT_APPLICABLE"
            if idx_opt <= 0
            else ("SUPPORTED" if share >= 0.5 else "NARROW"),
            "sp500_optimism": idx_opt,
            "share_of_stocks_optimistic": share,
            "rule": "index options not optimistic -> NOT_APPLICABLE; otherwise < 50 % of "
            "stocks optimistic = NARROW, else SUPPORTED",
        }
    )
    frag = _v(spx, "gamma_fragility")
    out["q7_nonlinear_feedback_risk"] = (
        {"answer": "INSUFFICIENT_DATA"}
        if frag is None
        else {
            "answer": "ELEVATED" if frag > 0.2 else "LOW",
            "gamma_fragility": frag,
            "rule": "S&P 500 cluster proxy gamma fragility > 0.2 (POSITIONING_PROXY)",
        }
    )
    for v in out.values():
        v.setdefault("flags", ["UNCALIBRATED", "RULE_BASED"])
    return out
