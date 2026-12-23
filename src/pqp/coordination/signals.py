"""Layer 2 - strategy signal adapters (`signal-adapter-v1`).

Each adapter reads the ACTUAL output of an existing engine and returns normalized Signals; the
engine's own output is kept verbatim in `raw` and never altered. Nothing here recomputes a
trend, an IV or a valuation.

Direction (11.2): STRONG_BULLISH / BULLISH / NEUTRAL / BEARISH / STRONG_BEARISH / UNKNOWN.
    from a score s in [-1, 1]:  |s| < directional -> NEUTRAL; >= strong -> STRONG_*; None -> UNKNOWN
Horizon: INTRADAY / SHORT / MEDIUM / LONG (multi-timeframe rows mapped by configuration).
Validity: VALID, STALE (older than max_age_days for its strategy), UNKNOWN (no usable value),
INVALID (the engine reported an error). A STALE or UNKNOWN signal is shown but never counts as
confirmation.

Adapters:
    CTA        the CTA daily ensemble row (direction, strength label, confidence, composite);
               horizon MEDIUM ("medium / long-term trend"). With a negative trend CTA reports
               NEUTRAL (long-only mode) or SHORT (long-short mode); the normalized direction
               then says BEARISH and CTA's own action stays in raw. A short target is applied
               as 0 to a long-only portfolio by `coordinate` (P11-I6).
    MTF_<tf>   the CTA multi-timeframe engine's per-timeframe scores (the existing calculation,
               reused); 4H / 1H SHORT, 30M / 15M INTRADAY, 1D MEDIUM (configurable).
    OPTIONS    options sentiment `directional_optimism` (risk reversal + put/call volume) when
               the options engine runs; otherwise the 25-delta risk reversal of the options
               edge page, clip((IV_call25 - IV_put25) / rr25_full_scale). Missing -> UNKNOWN,
               never bullish or bearish by default. UNCALIBRATED.
    DCF        the valuation engine's status (UNDERVALUED .. SEVERELY_OVERVALUED); horizon LONG;
               kind VALUATION_CONTEXT - a medium / long-term reference, not a trading signal.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from typing import Any

from pqp.coordination.config import CoordinationConfig
from pqp.portfolio_risk.common import fingerprint

VERSION = "signal-adapter-v1"
DIRECTIONS = ("STRONG_BULLISH", "BULLISH", "NEUTRAL", "BEARISH", "STRONG_BEARISH", "UNKNOWN")
HORIZONS = ("INTRADAY", "SHORT", "MEDIUM", "LONG")
VALID, STALE, UNKNOWN, INVALID = "VALID", "STALE", "UNKNOWN", "INVALID"
SIGN = {"STRONG_BULLISH": 1, "BULLISH": 1, "NEUTRAL": 0, "BEARISH": -1, "STRONG_BEARISH": -1}
VALUATION_DIRECTION = {
    "UNDERVALUED": "BULLISH",
    "FAIRLY_VALUED": "NEUTRAL",
    "OVERVALUED": "BEARISH",
    "SEVERELY_OVERVALUED": "STRONG_BEARISH",
}
VALUATION_LABEL = {
    "UNDERVALUED": "CHEAP",
    "FAIRLY_VALUED": "FAIR",
    "OVERVALUED": "EXPENSIVE",
    "SEVERELY_OVERVALUED": "EXTREMELY_EXPENSIVE",
}


@dataclass(frozen=True)
class Signal:
    instrument: str
    strategy: str  # CTA | MTF_4H | ... | OPTIONS | DCF
    family: str  # TREND | TIMEFRAME | OPTIONS | VALUATION
    direction: str
    strength: float | None  # |score| on the engine's own scale
    score: float | None  # signed engine score, [-1, 1] where the engine has one
    confidence: float | None  # only when the engine provides it
    horizon: str
    data_time: str | None
    model_version: str
    input_version: str
    validity: str
    explanation: str
    risk_context: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    flags: tuple[str, ...] = ()
    kind: str = "TRADING_SIGNAL"

    @property
    def id(self) -> str:
        return f"{self.instrument}:{self.strategy}"

    @property
    def sign(self) -> int:
        return SIGN.get(self.direction, 0)

    @property
    def usable(self) -> bool:
        return self.validity == VALID and self.direction != "UNKNOWN"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self) | {"id": self.id}


def direction_of(score: float | None, cfg: CoordinationConfig) -> str:
    if score is None or not math.isfinite(score):
        return "UNKNOWN"
    a = abs(score)
    if a < cfg.directional_threshold:
        return "NEUTRAL"
    side = "BULLISH" if score > 0 else "BEARISH"
    return f"STRONG_{side}" if a >= cfg.strong_threshold else side


def _age_days(t: date | datetime | str | None, now: datetime) -> float | None:
    if t is None:
        return None
    if isinstance(t, str):
        try:
            t = datetime.fromisoformat(t) if "T" in t or " " in t else date.fromisoformat(t)
        except ValueError:
            return None
    if isinstance(t, datetime):
        ref = now if t.tzinfo is not None else now.replace(tzinfo=None)
        return (ref - t).total_seconds() / 86400
    return float((now.date() - t).days)


def _validity(age: float | None, limit: float, has_value: bool) -> tuple[str, list[str]]:
    if not has_value:
        return UNKNOWN, ["MISSING_DATA"]
    if age is None:
        return UNKNOWN, ["NO_TIMESTAMP"]
    if age > limit:
        return STALE, [f"STALE_DATA:{age:.1f}d>{limit:g}d"]
    return VALID, []


def _iso(t: Any) -> str | None:
    return t.isoformat() if isinstance(t, date | datetime) else (str(t) if t else None)


def from_cta(row: Mapping[str, Any] | None, symbol: str, now: datetime,
             cfg: CoordinationConfig, error: str | None = None) -> list[Signal]:  # fmt: skip
    """CTA daily ensemble + every multi-timeframe row of the same CTA result."""
    if row is None or error:
        return [Signal(symbol, "CTA", "TREND", "UNKNOWN", None, None, None, "MEDIUM", None,
                       "cta-v1", "none", INVALID if error else UNKNOWN,
                       f"CTA result unavailable: {error or 'not computed'}",
                       raw={"error": error}, flags=("MISSING_DATA",))]  # fmt: skip
    raw = dict(row)
    comp = row.get("composite")
    day = row.get("date")
    age = _age_days(day, now)
    model = str((row.get("config") or {}).get("version") or "cta-v1")
    inp = fingerprint(symbol, _iso(day), row.get("close"))
    validity, flags = _validity(age, cfg.max_age_days.get("CTA", 4.0), comp is not None)
    cta_dir = str(row.get("direction") or "NEUTRAL")
    label = row.get("strength_label")
    if comp is None:
        direction = "UNKNOWN"
    elif cta_dir == "LONG":
        direction = "STRONG_BULLISH" if label == "STRONG" else "BULLISH"
    elif cta_dir == "SHORT":
        direction = "STRONG_BEARISH" if label == "STRONG" else "BEARISH"
    else:
        direction = direction_of(comp, cfg)
        direction = direction if direction in ("BEARISH", "STRONG_BEARISH") else "NEUTRAL"
        if direction != "NEUTRAL":
            flags.append("CTA_LONG_ONLY_NO_SHORT_POSITION")
    pos = row.get("position") or {}
    ctx = {"regime": row.get("regime"), "vol_percentile": row.get("vol_percentile"),
           "atr_pct": row.get("atr_pct"), "hv20": row.get("hv20"),
           "cta_target_weight": pos.get("weight"), "cta_binding": pos.get("binding"),
           "close": row.get("close"), "sector": row.get("sector")}  # fmt: skip
    expl = (f"CTA ensemble composite {comp:+.2f} -> {cta_dir} ({label}), confidence "
            f"{row.get('confidence_label')}; regime {row.get('regime')}"
            if comp is not None else "CTA composite unavailable")  # fmt: skip
    out = [Signal(symbol, "CTA", "TREND", direction, abs(comp) if comp is not None else None,
                  comp, row.get("confidence"), "MEDIUM", _iso(day), model, inp, validity, expl,
                  ctx, raw, tuple(flags + list(row.get("flags") or [])[:8]))]  # fmt: skip
    for tf, score in (row.get("timeframes") or {}).items():
        hz = cfg.timeframe_horizons.get(tf, "SHORT")
        v, fl = _validity(age, cfg.max_age_days.get("MTF", 4.0), score is not None)
        out.append(Signal(
            symbol, f"MTF_{tf.upper()}", "TIMEFRAME", direction_of(score, cfg),
            abs(score) if score is not None else None, score, None, hz, _iso(day),
            "cta-mtf-v1", inp, v,
            f"{tf} trend score {score:+.2f} (EMA spread, TS momentum, channel position)"
            if score is not None else f"{tf}: no completed bars",
            {"timeframe": tf}, {"timeframe": tf, "score": score,
                                "long_term": row.get("long_term"),
                                "short_term": row.get("short_term")},
            tuple(fl)))  # fmt: skip
    return out


def from_options(symbol: str, now: datetime, cfg: CoordinationConfig,
                 sentiment: Mapping[str, Any] | None = None,
                 edge: Mapping[str, Any] | None = None) -> Signal:  # fmt: skip
    """Options momentum confirmation. Sentiment engine first, edge-page risk reversal second."""
    limit = cfg.max_age_days.get("OPTIONS", 1.0)
    comp = ((sentiment or {}).get("components") or {}).get("directional_optimism") or {}
    if sentiment and comp.get("score") is not None:
        score = float(comp["score"])
        t = sentiment.get("as_of")
        v, fl = _validity(_age_days(t, now), limit, True)
        metrics = sentiment.get("metrics") or {}
        return Signal(symbol, "OPTIONS", "OPTIONS", direction_of(score, cfg), abs(score), score,
                      comp.get("confidence"), "SHORT", _iso(t),
                      str(sentiment.get("rule_version") or "options-sentiment-v1"),
                      fingerprint(symbol, t), v,
                      f"directional optimism {score:+.2f} (25d risk reversal, put/call volume); "
                      "UNCALIBRATED, a confirmation input, not a forecast",
                      {"provider": sentiment.get("provider"),
                       "metrics": sorted(metrics)[:12]},
                      dict(sentiment), tuple([*fl, "UNCALIBRATED"]))  # fmt: skip
    summ = ((edge or {}).get("options_edge") or {}).get("summary") if edge else None
    if summ:
        c25, p25 = summ.get("call25_iv"), summ.get("put25_iv")
        t = (edge or {}).get("generated_at")
        if c25 is not None and p25 is not None:
            rr = c25 - p25
            score = max(-1.0, min(1.0, rr / cfg.rr25_full_scale))
            v, fl = _validity(_age_days(t, now), limit, True)
            return Signal(symbol, "OPTIONS", "OPTIONS", direction_of(score, cfg), abs(score),
                          score, None, "SHORT", _iso(t), "options-edge-rr25-v1",
                          fingerprint(symbol, t, c25, p25), v,
                          f"25-delta risk reversal {rr:+.3f} (call25 IV {c25:.2f} - put25 IV "
                          f"{p25:.2f}); scaled by {cfg.rr25_full_scale}; UNCALIBRATED",
                          {"iv30": summ.get("iv30"), "rv20": summ.get("rv20"),
                           "iv30_rank": summ.get("iv30_rank"),
                           "iv30_over_rv20": summ.get("iv30_over_rv20")},
                          {"summary": dict(summ), "generated_at": t},
                          tuple([*fl, "UNCALIBRATED", "SOURCE_RISK_REVERSAL_ONLY"]))  # fmt: skip
    return Signal(symbol, "OPTIONS", "OPTIONS", "UNKNOWN", None, None, None, "SHORT", None,
                  "none", "none", UNKNOWN,
                  "no options data: options momentum is UNKNOWN (never assumed bullish or "
                  "bearish)", raw={"sentiment": None, "edge": bool(edge)},
                  flags=("MISSING_DATA",))  # fmt: skip


def from_valuation(symbol: str, value: Mapping[str, Any] | None, as_of: datetime | None,
                   now: datetime, cfg: CoordinationConfig,
                   status: str | None = None) -> Signal:  # fmt: skip
    rep = (value or {}).get("report") or {}
    st = rep.get("valuation_status")
    if st not in VALUATION_DIRECTION:
        return Signal(symbol, "DCF", "VALUATION", "UNKNOWN", None, None, None, "LONG",
                      _iso(as_of), "valuation-v1", "none", UNKNOWN,
                      f"no valuation ({status or st or 'not available'})",
                      raw=dict(value or {}), flags=("MISSING_DATA",),
                      kind="VALUATION_CONTEXT")  # fmt: skip
    mos = rep.get("margin_of_safety")
    v, fl = _validity(_age_days(as_of, now), cfg.max_age_days.get("DCF", 120.0), True)
    street = (value or {}).get("street") or {}
    return Signal(
        symbol, "DCF", "VALUATION", VALUATION_DIRECTION[st],
        abs(mos) if isinstance(mos, int | float) else None,
        mos if isinstance(mos, int | float) else None, rep.get("confidence"), "LONG",
        _iso(as_of), "valuation-v1", fingerprint(symbol, rep.get("fair_value"), st), v,
        f"DCF {VALUATION_LABEL[st]}: fair value {rep.get('fair_value')}, price "
        f"{rep.get('current_price')}, margin of safety {mos}; a medium / long-term reference, "
        "not a trading signal",
        {"valuation": VALUATION_LABEL[st], "fair_value": rep.get("fair_value"),
         "current_price": rep.get("current_price"), "street_verdict": street.get("verdict"),
         "data_status": rep.get("data_status")},
        {"report": {k: rep.get(k) for k in ("valuation_status", "fair_value",
                                            "margin_of_safety", "current_price",
                                            "valuation_score", "confidence", "scenarios")},
         "street": {k: street.get(k) for k in ("verdict", "central", "low", "high")}},
        tuple(fl), kind="VALUATION_CONTEXT")  # fmt: skip


def by_instrument(signals: Sequence[Signal]) -> dict[str, list[Signal]]:
    out: dict[str, list[Signal]] = {}
    for s in signals:
        out.setdefault(s.instrument, []).append(s)
    return out
