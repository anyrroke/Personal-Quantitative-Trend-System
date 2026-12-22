"""Portfolio report (WP8-9, `portfolio-report-v1`): snapshot + risk engine + limit checks /
portfolio risk level (E-06) + optional target-weight suggestion + assessments, one status, a
canonical JSON form (`allow_nan=False`) and an input fingerprint. Suggestions only.

status = the worst of the parts that were requested (OK < PARTIAL < INSUFFICIENT_DATA <
NOT_COMPARABLE < INVALID_INPUT); a missing or invalid part is never hidden behind valid ones.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from datetime import date, datetime
from enum import Enum

from pqp.portfolio.assessment import Assessment
from pqp.portfolio.contract import PortfolioInput
from pqp.portfolio.limits import LimitReport, RiskLimits, check_limits
from pqp.portfolio.optimize import TargetWeights, optimize
from pqp.portfolio.risk import RiskReport, risk_report
from pqp.portfolio.types import CALIBRATION, NO_EXECUTION, VERSION, Status, worst

REPORT_VERSION = "portfolio-report-v1"
LIMITATIONS = (
    "pure computation on user-supplied holdings and supplied market data; no broker or account",
    "synthetic-data verification only: no real-market validation of any metric or threshold",
    "all limits, thresholds and parameters are UNVALIDATED priors",
    "long-only, single base currency (no FX), no shorts / margin / derivatives",
    "risk history uses constant current weights (ex-ante view), daily simple returns",
    "no VaR / expected shortfall / stress scenarios (not in the roadmap Phase 8 list)",
    "suggestions for a human decision - nothing places, cancels or changes orders",
)


@dataclass(frozen=True, slots=True)
class PortfolioReport:
    version: str
    report_version: str
    as_of: str
    status: Status
    risk: RiskReport
    limits: LimitReport
    portfolio_risk_level: str  # E-06: R0..R4 or INSUFFICIENT_DATA
    target_weights: TargetWeights | None
    assessments: tuple[Assessment, ...]
    flags: tuple[str, ...]
    limitations: tuple[str, ...]
    input_fingerprint: str
    calibration: str = CALIBRATION
    note: str = NO_EXECUTION


def _plain(x: object) -> object:
    if isinstance(x, Enum):
        return x.value
    if isinstance(x, (datetime, date)):
        return x.isoformat()
    if is_dataclass(x) and not isinstance(x, type):
        return {f.name: _plain(getattr(x, f.name)) for f in fields(x)}
    if isinstance(x, Mapping):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    return x


def input_fingerprint(inp: PortfolioInput) -> str:
    text = json.dumps(_plain(inp), sort_keys=True, allow_nan=True, default=repr)
    return hashlib.sha256(text.encode()).hexdigest()


def report_to_dict(r: PortfolioReport) -> dict[str, object]:
    out = _plain(r)
    assert isinstance(out, dict)
    return out


def report_to_json(r: PortfolioReport) -> str:
    """Canonical JSON; raises ValueError if a NaN / Infinity were ever present."""
    return json.dumps(report_to_dict(r), sort_keys=True, allow_nan=False)


def build_portfolio_report(inp: PortfolioInput, limits: RiskLimits | None = None,
                           optimization: str | None = None, max_weight: float = 1.0,
                           assessments: Sequence[Assessment] = ()) -> PortfolioReport:  # fmt: skip
    rr = risk_report(inp)
    lr = check_limits(rr, limits)
    statuses = [rr.status, lr.status]
    flags = list(rr.flags)
    tw = None
    if optimization is not None:
        if rr.covariance_ids:
            tw = optimize(optimization, rr.covariance_ids, rr.covariance, max_weight)
            statuses.append(tw.status)
            flags += [f"OPTIMIZATION:{f}" for f in tw.flags]
        else:
            statuses.append(Status.INSUFFICIENT_DATA)
            flags.append("OPTIMIZATION_NOT_RUN: no covariance (history missing)")
    for a in assessments:
        if a.category == "INVALID_INPUT":
            statuses.append(Status.INVALID_INPUT)
    if lr.breaches:
        flags.append(f"LIMIT_BREACHES: {', '.join(lr.breaches)} (review, not an order)")
    return PortfolioReport(VERSION, REPORT_VERSION, rr.as_of, worst(statuses), rr, lr,
                           lr.level_name, tw, tuple(assessments), tuple(dict.fromkeys(flags)),
                           LIMITATIONS, input_fingerprint(inp))  # fmt: skip
