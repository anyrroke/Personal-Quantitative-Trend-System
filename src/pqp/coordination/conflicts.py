"""11.7 Strategy conflict detection (`conflicts-v1`). Each conflict is reported on its own - with
type, strategies involved, reason, severity and handling - and is never folded into a single
weighted score.

    A OPPORTUNITY      strategies disagree on direction: long-term trend MIXED, or options
                       strongly opposite to the long-term trend
    B TIMING           long-term trend directional, short-term rows WEAKENING / BREAKDOWN
    CONFIRMATION       long-term trend directional, options neutral or opposite (not strongly):
                       weaker confirmation, NOT a predicted reversal
    C VALUATION        trend and DCF valuation point opposite ways (e.g. bullish trend,
                       OVERVALUED / SEVERELY_OVERVALUED); the trend signal is not negated
    D PORTFOLIO_RISK   opportunity exists but the portfolio cannot take more of that risk
                       (budget breach after the trade; high-volatility regime) - from coordinate
    E DATA             stale / unknown / failed inputs, or prices that disagree between sources
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pqp.coordination.config import CoordinationConfig
from pqp.coordination.signals import INVALID, STALE, UNKNOWN, Signal

VERSION = "conflicts-v1"
TYPES = {
    "A": "OPPORTUNITY_CONFLICT",
    "B": "TIMING_CONFLICT",
    "CONFIRMATION": "CONFIRMATION_CONFLICT",
    "C": "VALUATION_CONFLICT",
    "D": "PORTFOLIO_RISK_CONFLICT",
    "E": "DATA_CONFLICT",
}


def _c(code: str, strategies: Sequence[str], reason: str, severity: str, handling: str,
       **extra: Any) -> dict[str, Any]:  # fmt: skip
    return {"type": TYPES[code], "code": code, "strategies": list(strategies), "reason": reason,
            "severity": severity, "handling": handling, **extra}  # fmt: skip


def detect(symbol: str, sigs: Sequence[Signal], cons: Mapping[str, Any],
           cfg: CoordinationConfig, prices: Mapping[str, float | None] | None = None
           ) -> list[dict[str, Any]]:  # fmt: skip
    out: list[dict[str, Any]] = []
    lt = cons["long_term_trend"]
    ld = lt["direction"]
    ls = 1 if ld.startswith("BULLISH") else -1 if ld.startswith("BEARISH") else 0
    opt = next((s for s in sigs if s.family == "OPTIONS"), None)
    val = next((s for s in sigs if s.family == "VALUATION"), None)
    cta = next((s for s in sigs if s.strategy == "CTA"), None)
    if ld == "MIXED":
        out.append(_c("A", lt["signals"], "long-term trend signals disagree in sign",
                      "HIGH", "no directional basis for new risk until they agree"))  # fmt: skip
    if ls and opt and opt.usable and opt.sign == -ls and opt.direction.startswith("STRONG"):
        out.append(_c("A", ["CTA", "OPTIONS"],
                      f"long-term trend {ld} but options {opt.direction}", "HIGH",
                      "treat as opposing evidence; review before adding; not proof of a "
                      "reversal"))  # fmt: skip
    st = cons["short_term_trend"]["direction"]
    if ls and st in ("WEAKENING", "BREAKDOWN"):
        rows = cons["short_term_trend"]["not_confirming"]
        out.append(_c("B", ["CTA", *rows],
                      f"long-term {ld}, short-term {st} ({', '.join(rows)})",
                      "HIGH" if st == "BREAKDOWN" else "MEDIUM",
                      "keep the long-term view; re-evaluate entry timing; stage or defer new "
                      "risk (timing_conflict_scale)", short_term=st))  # fmt: skip
    if (
        ls
        and opt
        and opt.usable
        and not (opt.sign == -ls and opt.direction.startswith("STRONG"))
        and opt.sign != ls
    ):
        out.append(
            _c(
                "CONFIRMATION",
                ["CTA", "OPTIONS"],
                f"long-term {ld} but options momentum {opt.direction}: confirmation weaker",
                "MEDIUM",
                "lower confirmation only; options weakening is not a predicted reversal",
            )
        )
    if ls and val and val.usable and val.sign == -ls:
        severe = val.direction.startswith("STRONG")
        out.append(_c("C", ["CTA", "DCF"],
                      f"trend {ld} while valuation is {val.risk_context.get('valuation')}",
                      "HIGH" if severe else "MEDIUM",
                      "trend signal not negated; valuation is medium / long-term context; size "
                      "within budget and watch valuation risk", severe=severe))  # fmt: skip
    for s in sigs:
        if s.validity in (STALE, UNKNOWN, INVALID):
            out.append(_c("E", [s.strategy], f"{s.id} is {s.validity} ({', '.join(s.flags)})",
                          "MEDIUM" if s.family in ("TREND", "TIMEFRAME") else "LOW",
                          "excluded from confirmation; never shown as current"))  # fmt: skip
    if prices:
        known = {k: v for k, v in prices.items() if v}
        if len(known) >= 2:
            lo, hi = min(known.values()), max(known.values())
            if lo > 0 and hi / lo - 1 > cfg.price_mismatch_tolerance:
                out.append(
                    _c(
                        "E",
                        sorted(known),
                        f"prices disagree between sources: {known}",
                        "MEDIUM",
                        "check the data sources before acting",
                        prices=known,
                    )
                )
    if cta is None:
        out.append(_c("E", ["CTA"], f"{symbol}: no CTA signal", "MEDIUM", "no trend basis"))
    return out


def portfolio_conflict(symbol: str, reasons: Sequence[str], checks: Sequence[Mapping[str, Any]]
                       ) -> dict[str, Any]:  # fmt: skip
    return _c("D", ["CTA", "PORTFOLIO_RISK"], f"{symbol}: " + "; ".join(reasons), "HIGH",
              "portfolio risk limits take precedence over the new position",
              checks=[dict(c) for c in checks])  # fmt: skip
