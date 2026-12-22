"""Per-underlying options sentiment: metric bundle + component scores.

Components are deterministic piecewise-linear maps of the metrics onto [-1, +1] (sign shown
per component). Anchors are documented constants (RULE_VERSION) and UNCALIBRATED - they are
not fitted to outcomes; `calibration.py` evaluates what can be evaluated on real history.
A component's confidence = (share of its inputs present) x (mean input confidence); a
component with no input is None, never 0."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime

from pqp.options_intel import positioning as pos
from pqp.options_intel import vol
from pqp.options_intel.contracts import ChainSnapshot, Quality
from pqp.options_intel.vol import Metric

RULE_VERSION = "options-sentiment-v1"
STATUS_NOT_AVAILABLE = "NOT_AVAILABLE"
STATUS_PARTIAL = "PARTIAL_DATA"
STATUS_OK = "OK"
STATUS_STALE = "STALE_DATA"
STATUS_LOW_CONFIDENCE = "LOW_CONFIDENCE"


def clip(x: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


# component -> (description, sign convention, [(metric, transform description)])
COMPONENTS: Mapping[str, str] = {
    "directional_optimism": "+ = calls bid relative to puts: mean(clip(RR25/0.05), "
    "clip((0.7 - PCR_volume)/0.5))",
    "volatility_pricing": "+ = options rich vs realised: mean(clip((IV30/RV20 - 1)/0.5), "
    "2*IV_percentile - 1)",
    "call_crowding": "+ = crowded calls: mean(clip(call_skew_25d/0.03), clip((0.6 - PCR_OI)/0.4))",
    "downside_protection_demand": "+ = heavy put demand: mean(clip(put_skew_25d/0.08), "
    "clip((PCR_OI - 0.8)/0.6))",
    "gamma_fragility": "+ = negative proxy gamma: clip(-GEX / sum|GEX legs|) (POSITIONING_PROXY)",
    "event_premium": "+ = event priced: clip(event_premium / 0.10) (event move, total)",
    "tail_risk": "+ = tail priced: mean(clip(put_skew_25d/0.08), clip(-term_slope/0.05))",
}


@dataclass
class UnderlyingReport:
    underlying: str
    instrument_id: int | None
    asset_type: str
    provider: str
    as_of: datetime
    status: str
    underlying_price: float | None
    underlying_price_source: str
    metrics: dict[str, Metric] = field(default_factory=dict)
    components: dict[str, dict[str, object]] = field(default_factory=dict)
    unusual: list[dict[str, object]] = field(default_factory=list)
    flow: dict[str, object] = field(default_factory=dict)
    liquidity: float | None = None  # total open interest (contracts) - weighting input
    flags: list[str] = field(default_factory=list)
    rule_version: str = RULE_VERSION

    def as_dict(self) -> dict[str, object]:
        return {
            "underlying": self.underlying,
            "instrument_id": self.instrument_id,
            "asset_type": self.asset_type,
            "provider": self.provider,
            "as_of": self.as_of.isoformat(),
            "status": self.status,
            "underlying_price": self.underlying_price,
            "underlying_price_source": self.underlying_price_source,
            "metrics": {k: m.as_dict() for k, m in self.metrics.items()},
            "components": self.components,
            "unusual_activity": self.unusual,
            "flow": self.flow,
            "liquidity_open_interest": self.liquidity,
            "flags": self.flags,
            "rule_version": self.rule_version,
        }


def _gex_norm(snap: ChainSnapshot, gex: Metric) -> float | None:
    s = snap.underlying_price
    if gex.value is None or not s:
        return None
    gross = sum(
        abs(c.gamma) * float(c.open_interest) * pos.MULTIPLIER * s * s * 0.01
        for c in snap.usable
        if c.gamma is not None and c.open_interest
    )
    return gex.value / gross if gross > 0 else None


def _component(parts: Sequence[tuple[float | None, float]], n_inputs: int) -> dict[str, object]:
    present = [(v, conf) for v, conf in parts if v is not None]
    if not present:
        return {
            "score": None,
            "confidence": 0.0,
            "inputs_present": 0,
            "inputs": n_inputs,
            "flags": ["DATA_UNAVAILABLE"],
        }
    score = sum(v for v, _ in present) / len(present)
    conf = (len(present) / n_inputs) * (sum(c for _, c in present) / len(present))
    flags = ["UNCALIBRATED"] + (["LOW_CONFIDENCE"] if conf < 0.5 else [])
    return {
        "score": round(score, 4),
        "confidence": round(conf, 3),
        "inputs_present": len(present),
        "inputs": n_inputs,
        "flags": flags,
    }


def analyse(
    snap: ChainSnapshot | None,
    *,
    underlying: str,
    instrument_id: int | None,
    asset_type: str,
    now: datetime,
    r: float,
    closes: Sequence[float] = (),
    earnings: date | None = None,
    iv_history: Sequence[float] = (),
    trades: Sequence[pos.OptionTrade] = (),
    r_note: str = "",
) -> UnderlyingReport:
    if snap is None or not snap.usable:
        return UnderlyingReport(
            underlying,
            instrument_id,
            asset_type,
            snap.provider if snap else "-",
            now,
            STATUS_NOT_AVAILABLE,
            None,
            "-",
            flags=["DATA_UNAVAILABLE"] + (list(snap.flags) if snap else []),
        )
    m: dict[str, Metric] = {}
    ts = vol.term_structure(snap, now)
    iv30 = vol.constant_maturity_iv(ts, 30)
    for d in (30, 60, 90):
        v = vol.constant_maturity_iv(ts, d)
        m[f"iv{d}"] = (
            Metric(
                f"iv{d}",
                v,
                "constant-maturity ATM IV (total variance interpolation, no extrapolation)",
                "decimal",
                0.8,
                {"expiries": len(ts)},
            )
            if v is not None
            else vol.missing(
                f"iv{d}", "constant-maturity ATM IV", "decimal", "EXPIRIES_DO_NOT_BRACKET"
            )
        )
    e30 = vol.nearest_expiry(snap, now, 30)
    a = vol.atm_iv(snap, e30) if e30 else None
    m["atm_iv"] = (
        Metric(
            "atm_iv",
            a,
            "ATM IV of the expiry nearest 30 d",
            "decimal",
            0.8,
            {"expiry": e30.isoformat() if e30 else None},
        )
        if a is not None
        else vol.missing("atm_iv", "ATM IV", "decimal", "NO_ATM_IV")
    )
    m["term_structure_slope"] = vol.term_slope(snap, now)
    m.update(vol.skews(snap, now))
    rv20 = vol.realized_vol(closes, 20)
    m["historical_volatility_20d"] = (
        Metric(
            "historical_volatility_20d",
            rv20,
            "close-to-close RV, 20 d, x sqrt(252)",
            "decimal",
            0.9,
        )
        if rv20 is not None
        else vol.missing("historical_volatility_20d", "RV20", "decimal", "NOT_ENOUGH_CLOSES")
    )
    rv60 = vol.realized_vol(closes, 60)
    m["realized_volatility_60d"] = (
        Metric(
            "realized_volatility_60d", rv60, "close-to-close RV, 60 d, x sqrt(252)", "decimal", 0.9
        )
        if rv60 is not None
        else vol.missing("realized_volatility_60d", "RV60", "decimal", "NOT_ENOUGH_CLOSES")
    )
    m["iv_rv_ratio"] = vol.iv_rv(iv30, closes)
    m["iv_rank"], m["iv_percentile"] = vol.iv_rank_percentile(iv30, iv_history)
    m.update(pos.put_call_ratios(snap))
    m["gamma_exposure"] = pos.gamma_exposure(snap, now, r)
    m["gamma_flip"] = pos.gamma_flip(snap, now, r)
    m.update(pos.walls(snap, now))
    m["implied_move"] = pos.implied_move(snap, now)
    m.update(pos.earnings_move(snap, now, earnings))
    fl = pos.flow(trades)
    mv = {k: (x.value, x.confidence) for k, x in m.items()}

    def inp(name: str, f: Callable[[float], float]) -> tuple[float | None, float]:
        val, conf = mv.get(name, (None, 0.0))
        return (None if val is None else f(val), conf)

    gn = _gex_norm(snap, m["gamma_exposure"])
    comps = {
        "directional_optimism": _component(
            [
                inp("risk_reversal_25d", lambda x: clip(x / 0.05)),
                inp("put_call_volume_ratio", lambda x: clip((0.7 - x) / 0.5)),
            ],
            2,
        ),
        "volatility_pricing": _component(
            [
                inp("iv_rv_ratio", lambda x: clip((x - 1) / 0.5)),
                inp("iv_percentile", lambda x: 2 * x - 1),
            ],
            2,
        ),
        "call_crowding": _component(
            [
                inp("call_skew_25d", lambda x: clip(x / 0.03)),
                inp("put_call_oi_ratio", lambda x: clip((0.6 - x) / 0.4)),
            ],
            2,
        ),
        "downside_protection_demand": _component(
            [
                inp("put_skew_25d", lambda x: clip(x / 0.08)),
                inp("put_call_oi_ratio", lambda x: clip((x - 0.8) / 0.6)),
            ],
            2,
        ),
        "gamma_fragility": _component(
            [(None if gn is None else clip(-gn), m["gamma_exposure"].confidence)], 1
        ),
        "event_premium": _component([inp("event_premium", lambda x: clip(x / 0.10))], 1),
        "tail_risk": _component(
            [
                inp("put_skew_25d", lambda x: clip(x / 0.08)),
                inp("term_structure_slope", lambda x: clip(-x / 0.05)),
            ],
            2,
        ),
    }
    gf_flags = comps["gamma_fragility"]["flags"]
    comps["gamma_fragility"]["flags"] = [
        *(gf_flags if isinstance(gf_flags, list) else []),
        "POSITIONING_PROXY",
    ]
    flags = sorted(
        {f for c in snap.usable for f in c.quality_flags} & {"STALE_DATA", "NO_TWO_SIDED_QUOTE"}
    )
    stale = any(c.data_quality_status is Quality.STALE_DATA for c in snap.usable)
    present = [c for c in comps.values() if c["score"] is not None]
    if stale:
        status = STATUS_STALE
    elif len(present) < len(comps) or any(x.value is None for x in m.values()):
        status = STATUS_PARTIAL
    else:
        status = STATUS_OK
    confs = [float(str(c["confidence"])) for c in present]
    if confs and sum(confs) / len(confs) < 0.5:
        flags.append(STATUS_LOW_CONFIDENCE)
    flow_flags = fl.get("flags")
    if isinstance(flow_flags, list):
        flags += [str(f) for f in flow_flags]
    if r_note:
        flags.append(r_note)
    oi = sum(float(c.open_interest) for c in snap.usable if c.open_interest)
    return UnderlyingReport(
        underlying,
        instrument_id,
        asset_type,
        snap.provider,
        now,
        status,
        snap.underlying_price,
        snap.underlying_price_source,
        m,
        comps,
        pos.unusual_activity(snap),
        fl,
        oi or None,
        sorted(set(flags)),
    )
