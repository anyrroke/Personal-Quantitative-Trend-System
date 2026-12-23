"""11.3 Multi-strategy consensus (`consensus-v1`). No majority vote and no average across time
horizons: each horizon keeps its own view, and the long-term view is the reference the shorter
ones are compared with.

    long-term trend   CTA ensemble (+ the 1D multi-timeframe row): ALL usable signals of the same
                      sign -> that direction; signs differ -> MIXED; none usable -> UNKNOWN
    short-term trend  4H / 1H (SHORT) and 30M / 15M (INTRADAY) rows, relative to the long-term:
                      CONFIRMING   every usable one has the long-term sign
                      WEAKENING    some are neutral or opposite, but no SHORT-horizon row (4H/1H)
                                   is opposite
                      BREAKDOWN    a SHORT-horizon row (4H or 1H) is opposite
                      (no long-term direction: the short-term rows' own view)
    options           CONFIRMS / NEUTRAL / CONTRADICTS / UNKNOWN relative to the long-term trend
    fundamental       CHEAP / FAIR / EXPENSIVE / EXTREMELY_EXPENSIVE / UNKNOWN (context only)
    overall           UNKNOWN (no long-term view) | CONFLICTED (BREAKDOWN or options contradict)
                      | ALIGNED (CONFIRMING + options confirm + valuation not opposite)
                      | MOSTLY_ALIGNED (CONFIRMING, options neutral / unknown) | MIXED
A 15-minute row never overturns the long-term view: it can only make the short-term label
WEAKENING, which the timing check then uses."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pqp.coordination.signals import STALE, UNKNOWN, Signal

VERSION = "consensus-v1"


def _view(sigs: Sequence[Signal]) -> dict[str, Any]:
    use = [s for s in sigs if s.usable]
    if not use:
        return {"direction": "UNKNOWN", "signals": [s.id for s in sigs]}
    signs = {s.sign for s in use}
    if signs == {1}:
        d = "BULLISH"
    elif signs == {-1}:
        d = "BEARISH"
    elif signs == {0}:
        d = "NEUTRAL"
    elif 1 in signs and -1 in signs:
        d = "MIXED"
    else:  # directional + neutral
        d = "BULLISH_WEAK" if 1 in signs else "BEARISH_WEAK"
    strong = any(s.direction.startswith("STRONG") for s in use)
    return {"direction": d, "strong": strong, "signals": [s.id for s in use]}


def _sign(d: str) -> int:
    return 1 if d.startswith("BULLISH") else -1 if d.startswith("BEARISH") else 0


def analyse(sigs: Sequence[Signal]) -> dict[str, Any]:
    long_sigs = [s for s in sigs if s.family == "TREND" or
                 (s.family == "TIMEFRAME" and s.horizon in ("MEDIUM", "LONG"))]  # fmt: skip
    short_sigs = [s for s in sigs if s.family == "TIMEFRAME" and s.horizon in ("SHORT", "INTRADAY")]
    opt = next((s for s in sigs if s.family == "OPTIONS"), None)
    val = next((s for s in sigs if s.family == "VALUATION"), None)
    lv = _view(long_sigs)
    ls = _sign(lv["direction"]) if lv["direction"] not in ("MIXED", "UNKNOWN") else 0
    su = [s for s in short_sigs if s.usable]
    if ls and su:
        against = [s for s in su if s.sign == -ls]
        soft = [s for s in su if s.sign != ls]
        if any(s.horizon == "SHORT" for s in against):
            st = "BREAKDOWN"
        elif soft:
            st = "WEAKENING"
        else:
            st = "CONFIRMING"
        short = {"direction": st, "against": [s.id for s in against],
                 "not_confirming": [s.id for s in soft]}  # fmt: skip
    else:
        short = _view(short_sigs) | {"against": [], "not_confirming": []}
    if opt is None or not opt.usable:
        oc = "UNKNOWN"
    elif not ls:
        oc = opt.direction
    else:
        oc = "CONFIRMS" if opt.sign == ls else "CONTRADICTS" if opt.sign == -ls else "NEUTRAL"
    fund = (val.risk_context.get("valuation") if val and val.usable else None) or "UNKNOWN"
    val_against = bool(val and val.usable and ls and val.sign == -ls)
    if lv["direction"] in ("UNKNOWN",):
        overall = "UNKNOWN"
    elif short["direction"] == "BREAKDOWN" or oc == "CONTRADICTS":
        overall = "CONFLICTED"
    elif ls and short["direction"] == "CONFIRMING" and oc == "CONFIRMS" and not val_against:
        overall = "ALIGNED"
    elif (
        ls
        and short["direction"] == "CONFIRMING"
        and oc in ("NEUTRAL", "UNKNOWN")
        and not val_against
    ):
        overall = "MOSTLY_ALIGNED"
    else:
        overall = "MIXED"
    agreement = []
    for s in sigs:
        if s.family == "VALUATION" or s.family == "TREND":
            continue
        rel = ("UNUSABLE" if not s.usable else "AGREES" if ls and s.sign == ls else
               "OPPOSES" if ls and s.sign == -ls else "NEUTRAL")  # fmt: skip
        agreement.append({"signal": s.id, "horizon": s.horizon, "direction": s.direction,
                          "relation_to_long_term": rel})  # fmt: skip
    usable_dir = [a for a in agreement if a["relation_to_long_term"] in ("AGREES", "OPPOSES")]
    share = (sum(1 for a in usable_dir if a["relation_to_long_term"] == "AGREES")
             / len(usable_dir)) if usable_dir else None  # fmt: skip
    fresh = [{"signal": s.id, "validity": s.validity, "data_time": s.data_time,
              "flags": list(s.flags)} for s in sigs]  # fmt: skip
    warnings = [f"{s.id}: {s.validity}" for s in sigs if s.validity != "VALID"]
    return {
        "version": VERSION,
        "long_term_trend": lv,
        "short_term_trend": short,
        "options_confirmation": oc,
        "fundamental_valuation": fund,
        "overall_alignment": overall,
        "signal_agreement": {
            "rows": agreement,
            "agreeing_share": share,
            "note": "reported for transparency; not a vote",
        },
        "signal_conflict": [
            a["signal"] for a in agreement if a["relation_to_long_term"] == "OPPOSES"
        ],
        "time_horizon_conflict": short["direction"] in ("BREAKDOWN", "WEAKENING") and bool(ls),
        "signal_freshness": fresh,
        "data_quality_warnings": warnings,
        "stale": [s.id for s in sigs if s.validity == STALE],
        "unknown": [s.id for s in sigs if s.validity == UNKNOWN or s.direction == "UNKNOWN"],
    }
