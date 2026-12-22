"""DCF report: run all four scenarios + sensitivity, serialize, fingerprint (`dcf-engine-v1.1`).

calculation_status = the worst of: report-level validation (provenance / PIT, base financials,
market price, scenario set), every scenario, the sensitivity request. It is OK only when every
part is OK - an INVALID scenario is never hidden behind valid ones. data_status reports the PIT
evidence separately (PIT_COMPLETE / PIT_UNPROVEN / PIT_VIOLATION / DATA_INVALID).

The report is plain data: `report_to_dict` gives a JSON-safe mapping (dates ISO 8601) and
`report_to_json` a canonical JSON string (sorted keys, `allow_nan=False`: a NaN / Infinity can
never be serialized silently). `input_fingerprint` is the SHA-256 of the canonical input.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, is_dataclass
from datetime import date, datetime
from enum import Enum

from pqp.valuation.dcf_engine.model import (
    CALIBRATION,
    MODEL_VERSION,
    NO_ADVICE,
    CalcStatus,
    DCFInput,
    ScenarioName,
    lineage_valid,
    utc_date,
    validate_base,
    validate_price,
    validate_provenance,
    worst,
)
from pqp.valuation.dcf_engine.sensitivity import Matrix, sensitivity
from pqp.valuation.dcf_engine.valuation import ScenarioValuation, invalid_scenario, value_scenario

LIMITATIONS = (
    "pure model on explicitly supplied inputs: no data source, PIT resolver or database is used",
    "all ranges, drivers and multiples are UNVALIDATED assumptions, not estimates",
    "end-of-year discounting with one constant WACC per scenario",
    "years 6-10 converge linearly to the steady state; growth converges to terminal growth",
    "no tax credit on operating losses (net operating losses are not modelled)",
    "Gordon growth and exit multiple are separate methods and are never averaged",
    "value per share is as of the valuation date per share then outstanding; each cash flow is "
    "allocated to the shares outstanding when it arises (dilution = shares issued without cash "
    "consideration); no further dilution is assumed after year 10; buybacks are not modelled",
    "not connected to Phase 5 signals, Phase 7 back-tests, a risk engine or any trading",
    "not investment advice; margin of safety is not a trading signal",
)


@dataclass(frozen=True, slots=True)
class DCFReport:
    model_version: str
    calibration: str
    valuation_as_of: str
    valuation_date: str
    currency: str
    units: str
    shares_basis: str
    data_status: str
    assumption_status: str
    calculation_status: CalcStatus
    scenarios: tuple[ScenarioValuation, ...]
    sensitivity: tuple[Matrix, ...]
    market_price: float | None
    provenance: Mapping[str, object]
    lineage: tuple[str, ...]
    validation_errors: tuple[str, ...]
    flags: tuple[str, ...]
    limitations: tuple[str, ...]
    input_fingerprint: str
    note: str = NO_ADVICE

    def scenario(self, name: ScenarioName | str) -> ScenarioValuation | None:
        return next((s for s in self.scenarios if s.name == str(name)), None)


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


def _canonical(x: object) -> str:
    return json.dumps(_plain(x), sort_keys=True, allow_nan=True, default=repr)


def input_fingerprint(inp: DCFInput) -> str:
    return hashlib.sha256(_canonical(inp).encode()).hexdigest()


def report_to_dict(r: DCFReport) -> dict[str, object]:
    out = _plain(r)
    assert isinstance(out, dict)
    return out


def report_to_json(r: DCFReport) -> str:
    """Canonical JSON. Raises ValueError if any NaN / Infinity were present (they never are)."""
    return json.dumps(report_to_dict(r), sort_keys=True, allow_nan=False)


def _valuation_date(va: object) -> str:
    """R6-07: the UTC calendar date, the same rule PIT validation uses (a naive timestamp is
    shown as given; the report is DATA_INVALID anyway)."""
    if not isinstance(va, datetime):
        return str(va)
    return (utc_date(va) if va.utcoffset() is not None else va.date()).isoformat()


def run_dcf_engine(inp: DCFInput) -> DCFReport:
    p = inp.provenance
    errors, data_status, flags = validate_provenance(p)
    base_errors = validate_base(inp.base)
    errors += base_errors + validate_price(inp.market_price)
    names = [str(getattr(s, "name", "?")) for s in inp.scenarios]
    for n in ScenarioName:
        if names.count(n.value) != 1:
            errors.append(f"scenarios: {n.value} must appear exactly once "
                          f"(found {names.count(n.value)})")  # fmt: skip
    unknown = sorted(set(names) - {n.value for n in ScenarioName})
    if unknown:
        errors.append(f"scenarios: unknown names {unknown}")
    price = inp.market_price if not validate_price(inp.market_price) else None
    if inp.market_price is None:
        flags.append("NO_MARKET_PRICE: margin of safety not computed")
    results: list[ScenarioValuation] = []
    for s in inp.scenarios:
        if base_errors:
            results.append(invalid_scenario(s, ["base financials invalid - see validation_errors"]))
        else:
            results.append(value_scenario(inp.base, s, price))
    matrices: tuple[Matrix, ...] = ()
    if inp.sensitivity is not None:
        target = next((s for s, r in zip(inp.scenarios, results, strict=True)
                       if r.name == str(inp.sensitivity.scenario)), None)  # fmt: skip
        sv = next((r for r in results if r.name == str(inp.sensitivity.scenario)), None)
        if target is None or sv is None or sv.status is CalcStatus.INVALID_INPUT:
            errors.append(f"sensitivity: scenario {inp.sensitivity.scenario} not available "
                          "or invalid")  # fmt: skip
        else:
            matrices, sens_errors = sensitivity(inp.base, target, inp.sensitivity)
            errors += list(sens_errors)
    for r in results:
        flags += [f"{r.name}:{f}" for f in r.flags]
    statuses = [r.status for r in results] + ([CalcStatus.INVALID_INPUT] if errors else [])
    status = worst(statuses) if statuses else CalcStatus.INVALID_INPUT
    va = p.valuation_as_of
    return DCFReport(
        MODEL_VERSION, CALIBRATION, va.isoformat() if isinstance(va, datetime) else str(va),
        _valuation_date(va), str(p.currency),
        str(p.units), str(p.shares_basis), data_status, CALIBRATION, status, tuple(results),
        matrices, price, {k: _plain(v) for k, v in asdict(p).items()},
        tuple(p.lineage) if lineage_valid(p.lineage) else (),
        tuple(errors) + tuple(e for r in results for e in r.errors), tuple(dict.fromkeys(flags)),
        LIMITATIONS, input_fingerprint(inp),
    )  # fmt: skip
