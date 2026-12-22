"""Versioned quality rule sets for bars.

Rule sets are immutable and never edited in place: a change is a new version. Every
quality finding records the version that produced it (details.rule_version), so results
written under an older version stay interpretable and are never overwritten.

* bars-v1 - Phase 3B rules (one return limit for all intraday intervals, one for daily and
  longer; no session-open distinction). Kept for replay and audit only.
* bars-v2 - Phase 3B-R1 rules: caps per interval x asset type, session-open bars judged
  against daily caps (overnight gap), plus spike-and-revert detection relative to the
  instrument's own recent volatility.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from pqp.core.enums import AssetType, Interval

D = Decimal
SEVENTY_PERCENT = D("0.7")
TWENTY = D(20)
NINETY_PERCENT = D("0.90")


@dataclass(frozen=True, slots=True)
class PriceMoveRules:
    # Absolute |close/prev_close - 1| caps per (interval, asset type). Missing asset types
    # (OPTION / FUTURE) fall back to STOCK.
    caps: Mapping[tuple[Interval, AssetType], Decimal]
    # Judge the first intraday bar of a session against the daily cap (overnight gap).
    session_open_uses_daily_cap: bool = False
    # Spike-and-revert: |ret| > k * sigma and the next bar undoes >= revert_fraction of it.
    spike_k: Decimal | None = None
    sigma_window: int = 250
    sigma_min_samples: int = 60
    revert_fraction: Decimal = SEVENTY_PERCENT

    def cap(self, interval: Interval, asset_type: AssetType) -> Decimal:
        key = (interval, asset_type if asset_type in _CAPPED else AssetType.STOCK)
        return self.caps[key]


_CAPPED = frozenset({AssetType.STOCK, AssetType.ETF, AssetType.INDEX})


@dataclass(frozen=True, slots=True)
class RuleSet:
    version: str
    description: str
    price_moves: PriceMoveRules
    volume_spike_factor: Decimal = TWENTY
    volume_regression_drop: Decimal = NINETY_PERCENT  # new volume < 10% of old -> regression
    notes: tuple[str, ...] = field(default_factory=tuple)


def _table(
    rows: Mapping[Interval, tuple[str, str, str]],
) -> dict[tuple[Interval, AssetType], Decimal]:
    out: dict[tuple[Interval, AssetType], Decimal] = {}
    for interval, (stock, etf, index) in rows.items():
        out[(interval, AssetType.STOCK)] = D(stock)
        out[(interval, AssetType.ETF)] = D(etf)
        out[(interval, AssetType.INDEX)] = D(index)
    return out


INTRADAY = (Interval.M1, Interval.M5, Interval.M15, Interval.H1)
DAILY_PLUS = (Interval.D1, Interval.W1, Interval.MO1)

# Phase 3B behaviour, reproduced exactly (quality/base.py DEFAULT_THRESHOLDS).
BARS_V1 = RuleSet(
    version="bars-v1",
    description=(
        "Phase 3B: intraday limit 10%/10%/3%, daily-and-longer 35%/25%/15% (stock/ETF/index)"
    ),
    price_moves=PriceMoveRules(
        caps={
            **_table({iv: ("0.10", "0.10", "0.03") for iv in INTRADAY}),
            **_table({iv: ("0.35", "0.25", "0.15") for iv in DAILY_PLUS}),
        },
    ),
)

BARS_V2 = RuleSet(
    version="bars-v2",
    description=(
        "Phase 3B-R1: caps per interval x asset type, session-open bars vs daily caps, "
        "spike-and-revert at 6 sigma (MAD, 250 bars, min 60, >=70% reversal)"
    ),
    price_moves=PriceMoveRules(
        caps=_table(
            {
                Interval.M1: ("0.10", "0.05", "0.03"),
                Interval.M5: ("0.10", "0.05", "0.03"),
                Interval.M15: ("0.10", "0.05", "0.03"),
                Interval.H1: ("0.25", "0.15", "0.10"),
                Interval.D1: ("0.50", "0.25", "0.20"),
                Interval.W1: ("1.00", "0.40", "0.35"),
                Interval.MO1: ("1.50", "0.60", "0.50"),
            }
        ),
        session_open_uses_daily_cap=True,
        spike_k=D(6),
    ),
    notes=(
        "Calibrated on 808,520 stored yfinance bars (Phase 3B-R audit, 2026-11-07).",
        "Findings are WARNING (SUSPECT): real extreme moves need review, not rejection.",
    ),
)

RULESETS: Mapping[str, RuleSet] = {r.version: r for r in (BARS_V1, BARS_V2)}
ACTIVE_BAR_RULES = BARS_V2


def get_ruleset(version: str) -> RuleSet:
    try:
        return RULESETS[version]
    except KeyError:
        raise ValueError(f"unknown rule set {version!r}; known: {sorted(RULESETS)}") from None


def rules_to_json(rules: RuleSet) -> dict[str, object]:
    """Canonical, storable definition of a rule set (seeded into dq.rule_sets)."""
    pm = rules.price_moves
    return {
        "version": rules.version,
        "description": rules.description,
        "price_moves": {
            "caps": {
                f"{iv.value}:{at.value}": str(cap) for (iv, at), cap in sorted(pm.caps.items())
            },
            "session_open_uses_daily_cap": pm.session_open_uses_daily_cap,
            "spike_k": str(pm.spike_k) if pm.spike_k is not None else None,
            "sigma_window": pm.sigma_window,
            "sigma_min_samples": pm.sigma_min_samples,
            "revert_fraction": str(pm.revert_fraction),
        },
        "volume_spike_factor": str(rules.volume_spike_factor),
        "volume_regression_drop": str(rules.volume_regression_drop),
        "notes": list(rules.notes),
    }
