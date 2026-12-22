"""VIX snapshot and the fear & greed index `fear-greed-v1`.

Every input is a real series handed in by the caller as [(date, value)], oldest first; nothing
here fetches, fills or interpolates. A component without enough history is reported as missing,
never estimated."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from math import isfinite
from typing import Any

RULE_VERSION = "fear-greed-v1"
STATUS_NOTE = "UNVERIFIED: research only, parameters UNVALIDATED, not investment advice"
WINDOW = 252  # percentile window (observations)
MIN_OBS = 60  # fewer -> component not scored
MIN_COMPONENTS = 4
STALE_DAYS = 7
HISTORY_DAYS = 60
VIX_SOURCE_TOLERANCE = 0.01

Series = Sequence[tuple[date, float]]

BANDS: tuple[tuple[float, str], ...] = (
    (25.0, "EXTREME_FEAR"),
    (45.0, "FEAR"),
    (55.0, "NEUTRAL"),
    (75.0, "GREED"),
    (101.0, "EXTREME_GREED"),
)
VIX_LEVELS: tuple[tuple[float, str], ...] = (
    (15.0, "LOW"),
    (20.0, "NORMAL"),
    (30.0, "ELEVATED"),
    (float("inf"), "FEAR"),
)


@dataclass(frozen=True)
class Component:
    key: str
    label: str
    greed_when_high: bool
    source: str
    proxy: bool = False


COMPONENTS: tuple[Component, ...] = (
    Component("momentum", "S&P 500 vs its 125-day average", True, "Yahoo ^GSPC"),
    Component("volatility", "VIX vs its 50-day average", False, "Cboe VIX"),
    Component("put_call", "Equity put/call ratio, 5-day mean", False, "Cboe daily statistics"),
    Component("junk_bond", "High-yield minus investment-grade spread", False, "FRED ICE BofA"),
    Component("safe_haven", "SPY minus IEF 20-day return", True, "Yahoo adjusted close"),
    Component(
        "breadth_proxy",
        "PROXY: RSP minus SPY 20-day return",
        True,
        "Yahoo adjusted close",
        proxy=True,
    ),
)


def clean(series: Series) -> list[tuple[date, float]]:
    """Sorted, de-duplicated (last wins), finite values only."""
    out: dict[date, float] = {}
    for d, v in series:
        if v is not None and isfinite(v):
            out[d] = float(v)
    return sorted(out.items())


def band(score: float, table: Sequence[tuple[float, str]] = BANDS) -> str:
    for upper, code in table:
        if score < upper:
            return code
    return table[-1][1]


def percentile_rank(values: Sequence[float], x: float) -> float:
    """0..100; ties count half (mid-rank)."""
    below = sum(1 for v in values if v < x)
    equal = sum(1 for v in values if v == x)
    return 100.0 * (below + 0.5 * equal) / len(values)


# ---- raw component series ------------------------------------------------------------------


def ratio_to_sma(series: Series, n: int) -> list[tuple[date, float]]:
    """value / simple moving average of the last n values (including today) - 1."""
    s = clean(series)
    out = []
    for i in range(n - 1, len(s)):
        sma = sum(v for _, v in s[i - n + 1 : i + 1]) / n
        if sma > 0:
            out.append((s[i][0], s[i][1] / sma - 1.0))
    return out


def rolling_mean(series: Series, n: int) -> list[tuple[date, float]]:
    s = clean(series)
    return [(s[i][0], sum(v for _, v in s[i - n + 1 : i + 1]) / n) for i in range(n - 1, len(s))]


def spread(a: Series, b: Series) -> list[tuple[date, float]]:
    """a - b on the dates both have."""
    mb = dict(clean(b))
    return [(d, v - mb[d]) for d, v in clean(a) if d in mb]


def return_spread(a: Series, b: Series, n: int) -> list[tuple[date, float]]:
    """n-observation return of a minus that of b, on dates both have (aligned first)."""
    mb = dict(clean(b))
    pairs = [(d, v, mb[d]) for d, v in clean(a) if d in mb]
    out = []
    for i in range(n, len(pairs)):
        d, va, vb = pairs[i]
        _, pa, pb = pairs[i - n]
        if pa > 0 and pb > 0:
            out.append((d, (va / pa - 1.0) - (vb / pb - 1.0)))
    return out


def component_series(inputs: Mapping[str, Series]) -> dict[str, list[tuple[date, float]]]:
    """Raw daily values per component from the named inputs; a missing input -> no series.
    Inputs: gspc, vix, equity_pc, hy_oas, ig_oas, spy, ief, rsp."""

    def has(*keys: str) -> bool:
        return all(len(clean(inputs.get(k, ()))) > 0 for k in keys)

    out: dict[str, list[tuple[date, float]]] = {}
    if has("gspc"):
        out["momentum"] = ratio_to_sma(inputs["gspc"], 125)
    if has("vix"):
        out["volatility"] = ratio_to_sma(inputs["vix"], 50)
    if has("equity_pc"):
        out["put_call"] = rolling_mean(inputs["equity_pc"], 5)
    if has("hy_oas", "ig_oas"):
        out["junk_bond"] = spread(inputs["hy_oas"], inputs["ig_oas"])
    if has("spy", "ief"):
        out["safe_haven"] = return_spread(inputs["spy"], inputs["ief"], 20)
    if has("rsp", "spy"):
        out["breadth_proxy"] = return_spread(inputs["rsp"], inputs["spy"], 20)
    return out


# ---- scoring -------------------------------------------------------------------------------


def score_at(series: Sequence[tuple[date, float]], comp: Component,
             as_of: date) -> dict[str, Any]:  # fmt: skip
    """Score of one component using only observations dated <= as_of."""
    s = [(d, v) for d, v in series if d <= as_of]
    base: dict[str, Any] = {
        "key": comp.key, "label": comp.label, "source": comp.source, "proxy": comp.proxy,
        "greed_when_high": comp.greed_when_high,
    }  # fmt: skip
    if len(s) < MIN_OBS:
        return base | {"status": "INSUFFICIENT_DATA", "observations": len(s), "score": None,
                       "value": s[-1][1] if s else None,
                       "as_of": s[-1][0].isoformat() if s else None}  # fmt: skip
    window = [v for _, v in s[-WINDOW:]]
    d, v = s[-1]
    pct = percentile_rank(window, v)
    score = pct if comp.greed_when_high else 100.0 - pct
    return base | {"status": "OK", "observations": len(window), "value": v, "percentile": pct,
                   "score": score, "as_of": d.isoformat(),
                   "band": band(score)}  # fmt: skip


def composite(scored: Sequence[dict[str, Any]], latest: date) -> dict[str, Any]:
    """Average of the OK, non-stale component scores."""
    used = []
    for c in scored:
        if c["status"] != "OK":
            continue
        if date.fromisoformat(c["as_of"]) < latest - timedelta(days=STALE_DAYS):
            c["status"] = "STALE"
            continue
        used.append(c)
    if len(used) < MIN_COMPONENTS:
        return {"status": "INSUFFICIENT_DATA", "score": None, "components_used": len(used)}
    score = sum(c["score"] for c in used) / len(used)
    return {"status": "OK", "score": score, "band": band(score), "components_used": len(used)}


def fear_greed(inputs: Mapping[str, Series], loading: Sequence[str] = ()) -> dict[str, Any]:
    """The index now, its components and a 60-trading-day history (each day recomputed with the
    data known up to that day). `loading` names inputs still being fetched (reported, never
    filled)."""
    series = component_series(inputs)
    dates = sorted({d for s in series.values() for d, _ in s})
    base = {"rule_version": RULE_VERSION, "status_note": STATUS_NOTE,
            "parameters": {"window": WINDOW, "min_obs": MIN_OBS,
                           "min_components": MIN_COMPONENTS, "stale_days": STALE_DAYS,
                           "state": "UNVALIDATED"},
            "loading": list(loading)}  # fmt: skip
    if not dates:
        return base | {"status": "INSUFFICIENT_DATA", "score": None, "components": [
            {"key": c.key, "label": c.label, "source": c.source, "proxy": c.proxy,
             "status": "NO_DATA", "score": None} for c in COMPONENTS], "history": []}  # fmt: skip
    latest = dates[-1]
    scored = []
    for c in COMPONENTS:
        if c.key in series:
            scored.append(score_at(series[c.key], c, latest))
        else:
            scored.append({"key": c.key, "label": c.label, "source": c.source,
                           "proxy": c.proxy, "status": "NO_DATA", "score": None})  # fmt: skip
    now = composite(scored, latest)
    history = []
    for d in dates[-HISTORY_DAYS:]:
        day = [score_at(series[c.key], c, d) for c in COMPONENTS if c.key in series]
        h = composite(day, d)
        if h["score"] is not None:
            history.append({"date": d.isoformat(), "score": h["score"],
                            "components_used": h["components_used"]})  # fmt: skip
    return base | now | {"as_of": latest.isoformat(), "components": scored, "history": history}


# ---- VIX -----------------------------------------------------------------------------------


def term_state(ratio: float) -> str:
    if ratio < 0.90:
        return "STEEP_CONTANGO"  # calm
    if ratio < 1.0:
        return "CONTANGO"
    return "BACKWARDATION"  # near-term stress priced above 3-month


def vix_snapshot(indices: Mapping[str, Series], quote: Mapping[str, Any] | None) -> dict[str, Any]:
    """Latest VIX (delayed quote when given, else the last official close), level band,
    1-year percentile, term structure, VVIX / SKEW and the official daily history."""
    vix = clean(indices.get("VIX", ()))
    flags: list[str] = []
    out: dict[str, Any] = {"quote": dict(quote) if quote else None}
    if not vix and not quote:
        return out | {"status": "NO_DATA", "flags": ["VIX_UNAVAILABLE"]}
    last_close = vix[-1] if vix else None
    live = quote.get("last") if quote else None
    value = float(live) if live is not None else (last_close[1] if last_close else None)
    if value is None:
        return out | {"status": "NO_DATA", "flags": ["VIX_UNAVAILABLE"]}
    if quote is None:
        flags.append("VIX_QUOTE_UNAVAILABLE_USING_OFFICIAL_CLOSE")
    if quote and quote.get("prev_close") is not None and len(vix) >= 2:
        prev = float(quote["prev_close"])
        diff = min(abs(prev / c - 1.0) for _, c in vix[-2:])
        out["source_check"] = {"yahoo_prev_close": prev, "cboe_last_closes": vix[-2:],
                               "min_relative_diff": diff}  # fmt: skip
        if diff > VIX_SOURCE_TOLERANCE:
            flags.append("VIX_SOURCE_DISAGREEMENT")
    window = [v for _, v in vix[-WINDOW:]]
    term: dict[str, Any] = {}
    latest: dict[str, Any] = {}
    for name in ("VIX9D", "VIX3M", "VVIX", "SKEW"):
        s = clean(indices.get(name, ()))
        if s:
            latest[name] = {"date": s[-1][0].isoformat(), "close": s[-1][1]}
    v3m = dict(clean(indices.get("VIX3M", ())))
    v9d = dict(clean(indices.get("VIX9D", ())))
    if last_close and last_close[0] in v3m and v3m[last_close[0]] > 0:
        r = last_close[1] / v3m[last_close[0]]
        term["vix_vix3m"] = {"ratio": r, "state": term_state(r),
                             "date": last_close[0].isoformat()}  # fmt: skip
    if last_close and last_close[0] in v9d and last_close[1] > 0:
        term["vix9d_vix"] = {"ratio": v9d[last_close[0]] / last_close[1],
                             "date": last_close[0].isoformat()}  # fmt: skip
    return out | {
        "status": "OK",
        "value": value,
        "value_source": "quote" if live is not None else "official_close",
        "level": band(value, VIX_LEVELS),
        "percentile_1y": percentile_rank(window, value) if len(window) >= MIN_OBS else None,
        "official_close": ({"date": last_close[0].isoformat(), "close": last_close[1]}
                           if last_close else None),
        "term_structure": term,
        "related": latest,
        "history": [{"date": d.isoformat(), "close": v} for d, v in vix[-WINDOW:]],
        "flags": flags,
    }  # fmt: skip


__all__ = ["COMPONENTS", "RULE_VERSION", "fear_greed", "percentile_rank", "vix_snapshot"]
