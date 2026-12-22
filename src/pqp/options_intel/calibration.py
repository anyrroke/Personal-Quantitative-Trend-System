"""Point-in-time state statistics and out-of-sample probability calibration.

Inputs are daily series keyed by date (e.g. FRED SP500 / VIXCLS / VXVCLS). Point-in-time
rules:
* a feature at day t uses only values published up to and including t's close;
* forward returns at t use closes t+1 .. t+h (outcomes only);
* walk-forward: the prediction made at t is fitted ONLY on days j whose outcome window had
  closed by t (j + h <= t); quantile bucket edges are fitted on that same training set;
* evaluation days are spaced h apart (non-overlapping outcomes) so the bootstrap CI is not
  inflated by overlapping windows.
Probability = Laplace-smoothed event frequency in the feature's bucket (deterministic). Reported:
sample size, Brier score, climatology Brier, Brier skill score, expected calibration error
(10 bins), and a bootstrap 90 % CI of the Brier score."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise


def align(*series: Mapping[date, float]) -> tuple[list[date], list[list[float]]]:
    days = sorted(set.intersection(*(set(s) for s in series))) if series else []
    return days, [[s[d] for d in days] for s in series]


def rolling_rv(closes: Sequence[float], window: int = 20) -> list[float | None]:
    out: list[float | None] = [None] * len(closes)
    rets = [math.log(b / a) if a > 0 and b > 0 else float("nan") for a, b in pairwise(closes)]
    for i in range(window, len(closes)):
        w = rets[i - window : i]
        if any(math.isnan(x) for x in w):
            continue
        m = sum(w) / window
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / (window - 1) * 252.0)
    return out


def forward_returns(closes: Sequence[float], h: int) -> list[float | None]:
    return [
        closes[i + h] / closes[i] - 1.0 if i + h < len(closes) else None for i in range(len(closes))
    ]


def quantile_edges(values: Sequence[float], buckets: int) -> list[float]:
    xs = sorted(values)
    return [xs[min(len(xs) - 1, int(len(xs) * k / buckets))] for k in range(1, buckets)]


def bucket_of(x: float, edges: Sequence[float]) -> int:
    return sum(x > e for e in edges)


@dataclass(frozen=True)
class Calibration:
    event: str
    feature: str
    horizon_days: int
    sample_size: int
    brier: float | None
    climatology_brier: float | None
    brier_skill: float | None
    calibration_error: float | None  # ECE, 10 equal-width probability bins
    brier_ci90: tuple[float, float] | None
    base_rate: float | None
    current_bucket: int | None
    current_probability: float | None
    buckets: int
    min_train: int

    def as_dict(self) -> dict[str, object]:
        return dict(self.__dict__)


def training_indices(t: int, h: int) -> range:
    """Rows usable to fit the prediction made at day t: outcome windows j..j+h must have
    closed by t (j + h <= t). The point-in-time rule of the walk-forward."""
    return range(0, max(0, t - h + 1))


def walk_forward(
    feature: Sequence[float | None],
    outcome: Sequence[bool | None],
    h: int,
    *,
    event: str,
    feature_name: str,
    buckets: int = 5,
    min_train: int = 750,
    seed: int = 7,
    boot: int = 1000,
) -> Calibration:
    preds: list[tuple[float, bool, float]] = []  # (p, outcome, climatology p)
    n = len(feature)
    t = min_train + h
    while t < n:
        x, y = feature[t], outcome[t]
        if x is not None and y is not None:
            train = [
                (feature[j], outcome[j])
                for j in training_indices(t, h)
                if feature[j] is not None and outcome[j] is not None
            ]
            if len(train) >= min_train:
                fx = [float(a) for a, _ in train if a is not None]
                edges = quantile_edges(fx, buckets)
                b = bucket_of(float(x), edges)
                inb = [
                    bool(o) for a, o in train if a is not None and bucket_of(float(a), edges) == b
                ]
                p = (sum(inb) + 1) / (len(inb) + 2)
                clim = (sum(bool(o) for _, o in train) + 1) / (len(train) + 2)
                preds.append((p, bool(y), clim))
        t += h  # non-overlapping evaluation outcomes
    # current-state probability, fitted on everything whose outcome is known
    train_all = [
        (feature[j], outcome[j])
        for j in range(n)
        if feature[j] is not None and outcome[j] is not None
    ]
    cur_x = next((feature[i] for i in range(n - 1, -1, -1) if feature[i] is not None), None)
    cur_b = cur_p = base = None
    if train_all and cur_x is not None:
        fx = [float(a) for a, _ in train_all if a is not None]
        edges = quantile_edges(fx, buckets)
        cur_b = bucket_of(float(cur_x), edges)
        inb = [
            bool(o) for a, o in train_all if a is not None and bucket_of(float(a), edges) == cur_b
        ]
        cur_p = (sum(inb) + 1) / (len(inb) + 2)
        base = sum(bool(o) for _, o in train_all) / len(train_all)
    if not preds:
        return Calibration(
            event,
            feature_name,
            h,
            0,
            None,
            None,
            None,
            None,
            None,
            base,
            cur_b,
            cur_p,
            buckets,
            min_train,
        )
    brier = sum((p - y) ** 2 for p, y, _ in preds) / len(preds)
    clim = sum((c - y) ** 2 for _, y, c in preds) / len(preds)
    ece = 0.0
    for k in range(10):
        lo, hi = k / 10, (k + 1) / 10
        sel = [(p, y) for p, y, _ in preds if lo <= p < hi or (k == 9 and p == 1.0)]
        if sel:
            ece += (
                len(sel)
                / len(preds)
                * abs(sum(p for p, _ in sel) / len(sel) - sum(y for _, y in sel) / len(sel))
            )
    rng = random.Random(seed)
    stats = []
    for _ in range(boot):
        smp = [preds[rng.randrange(len(preds))] for _ in preds]
        stats.append(sum((p - y) ** 2 for p, y, _ in smp) / len(smp))
    stats.sort()
    ci = (stats[int(0.05 * boot)], stats[int(0.95 * boot) - 1])
    return Calibration(
        event,
        feature_name,
        h,
        len(preds),
        brier,
        clim,
        1.0 - brier / clim if clim > 0 else None,
        ece,
        ci,
        base,
        cur_b,
        cur_p,
        buckets,
        min_train,
    )


def _q(xs: Sequence[float], p: float) -> float:
    return xs[min(len(xs) - 1, int(p * len(xs)))]


def state_distribution(
    feature: Sequence[float | None],
    closes: Sequence[float],
    horizons: Sequence[int] = (1, 5, 10, 20),
    buckets: int = 5,
) -> dict[str, object]:
    """Forward-return distribution (quantiles, mean, sample size) of days whose feature sat in
    the same quantile bucket as the latest value. Descriptive (in-sample) - the out-of-sample
    check is walk_forward()."""
    vals = [float(x) for x in feature if x is not None]
    cur = next((x for x in reversed(feature) if x is not None), None)
    if cur is None or len(vals) < buckets * 20:
        return {"status": "INSUFFICIENT_HISTORY", "observations": len(vals)}
    edges = quantile_edges(vals, buckets)
    b = bucket_of(float(cur), edges)
    out: dict[str, object] = {"current_value": cur, "bucket": b, "buckets": buckets, "edges": edges}
    for h in horizons:
        fr = forward_returns(closes, h)
        xs = sorted(
            r
            for x, r in zip(feature, fr, strict=True)
            if x is not None and r is not None and bucket_of(float(x), edges) == b
        )
        if not xs:
            out[f"{h}d"] = {"n": 0}
            continue
        out[f"{h}d"] = {
            "n": len(xs),
            "mean": sum(xs) / len(xs),
            "p05": _q(xs, 0.05),
            "p25": _q(xs, 0.25),
            "median": _q(xs, 0.5),
            "p75": _q(xs, 0.75),
            "p95": _q(xs, 0.95),
            "share_negative": sum(x < 0 for x in xs) / len(xs),
        }
    return out
