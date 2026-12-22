"""One underlying's options edge report: the summary the daily IV archive stores, plus the
rich-IV, sell-put and deep-OTM-call lists (JSON-ready dicts)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date, datetime
from typing import Any

from pqp.options_edge import BASE_FLAGS, RULE_VERSION, deep_otm, sell_put
from pqp.options_edge.iv_rich import flagged, rich_iv
from pqp.options_intel.contracts import ChainSnapshot
from pqp.options_intel.vol import (
    atm_iv,
    constant_maturity_iv,
    delta_iv,
    iv_rank_percentile,
    nearest_expiry,
    realized_vol,
    term_structure,
)

MIN_HISTORY = 20  # design section 7: percentiles from 20 archived sessions, full at 252


def summary(snap: ChainSnapshot, now: datetime, closes: Sequence[float]) -> dict[str, Any]:
    """Underlying-level volatility numbers (also the row the daily IV archive writes)."""
    iv30 = constant_maturity_iv(term_structure(snap, now), 30)
    e30 = nearest_expiry(snap, now, 30)
    return {
        "spot": snap.underlying_price,
        "iv30": iv30,
        "atm_iv_30d_expiry": atm_iv(snap, e30) if e30 else None,
        "put25_iv": delta_iv(snap, e30, 0.25, call=False) if e30 else None,
        "call25_iv": delta_iv(snap, e30, 0.25, call=True) if e30 else None,
        "expiry_30d": e30.isoformat() if e30 else None,
        "rv20": realized_vol(closes, 20),
        "rv60": realized_vol(closes, 60),
    }


def _clean(v: Any) -> Any:
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list | tuple):
        return [_clean(x) for x in v]
    return v


def analyze(
    snap: ChainSnapshot,
    now: datetime,
    r: float,
    closes: Sequence[float],
    q: float = 0.0,
    earnings: date | None = None,
    earnings_move: float | None = None,
    iv30_history: Sequence[float] = (),
    top: int = 15,
) -> dict[str, Any]:
    s = summary(snap, now, closes)
    rank, pct = iv_rank_percentile(s["iv30"], iv30_history, min_obs=MIN_HISTORY)
    rich = rich_iv(snap, now, s["iv30"], s["rv20"], earnings)
    puts = sell_put.scan(snap, now, r, q, s["rv20"], s["rv60"], earnings, earnings_move)
    calls = deep_otm.scan(snap, now, r, q)
    spec = [x for x in calls if "DEEP_OTM_CALL_SPECULATION" in x.flags]
    rich_calls = [x for x in calls if "DEEP_OTM_CALL_OVERPRICED" in x.flags]
    verdicts: dict[str, int] = {}
    for p in puts:
        verdicts[p.verdict] = verdicts.get(p.verdict, 0) + 1
    iv_rv = s["iv30"] / s["rv20"] if s["iv30"] and s["rv20"] else None
    out = {
        "symbol": snap.underlying_symbol,
        "as_of": now.isoformat(),
        "provider": snap.provider,
        "data_flags": list(snap.flags),
        "rule_version": RULE_VERSION,
        "flags": list(BASE_FLAGS),
        "summary": {
            **s,
            "iv30_over_rv20": iv_rv,
            "iv30_rank": rank.value,
            "iv30_percentile": pct.value,
            "iv_history_sessions": len(iv30_history),
            "iv_history_status": "OK" if rank.value is not None else "INSUFFICIENT_IV_HISTORY",
            "earnings": earnings,
        },
        "iv_rich": {
            "contracts_checked": len(rich),
            "rich": [asdict(x) for x in flagged(rich)[:top]],
            "rich_vs_rv": len(flagged(rich, "IV_RICH_VS_RV")),
        },
        "sell_put": {
            "verdict_counts": verdicts,
            "best": [asdict(x) for x in puts if x.verdict != "NO_CALL"][:top],
        },
        "deep_otm_calls": {
            "count": len(calls),
            "speculation": [asdict(x) for x in spec[:top]],
            "overpriced": [asdict(x) for x in rich_calls[:top]],
            "top_premium": [asdict(x) for x in calls[:top]],
        },
    }
    return dict(_clean(out))
