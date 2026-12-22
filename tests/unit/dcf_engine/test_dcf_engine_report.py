"""DCF engine sensitivity, report serialization, reproducibility, lineage, PIT metadata and
architecture boundaries (SYNTHETIC TEST DATA)."""

import ast
import json
import math
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from pqp.valuation.dcf_engine.model import CalcStatus, DataQuality, ScenarioName, SensitivitySpec
from pqp.valuation.dcf_engine.report import (
    DCFReport,
    input_fingerprint,
    report_to_dict,
    report_to_json,
    run_dcf_engine,
)
from pqp.valuation.dcf_engine.sensitivity import sensitivity
from pqp.valuation.dcf_engine.valuation import value_scenario
from tests.unit.dcf_engine.fixtures import AS_OF, BASE, PROV, dcf_input, scenario

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "src" / "pqp" / "valuation" / "dcf_engine"


def matrix(r: DCFReport, name: str):  # type: ignore[no-untyped-def]
    return next(m for m in r.sensitivity if m.name == name)


# ---- 16-19 sensitivity -------------------------------------------------------------------------


def test_wacc_x_growth_matrix_values_and_monotonicity() -> None:
    r = run_dcf_engine(dcf_input())
    m = matrix(r, "wacc_x_terminal_growth")
    assert m.rows == (0.07, 0.08, 0.09) and m.cols == (0.01, 0.02, 0.03)
    for row in m.cells:
        for c in row:
            ref = value_scenario(BASE, replace(scenario(), terminal_growth=c.col),
                                 wacc_override=c.row).gordon  # fmt: skip
            assert ref is not None and c.value == ref.intrinsic_value_per_share
    vals = [[c.value for c in row] for row in m.cells]
    assert all(row == sorted(row) for row in vals)  # higher g -> higher value
    assert all(vals[i][j] > vals[i + 1][j] for i in range(2) for j in range(3))


def test_wacc_x_multiple_matrix() -> None:
    m = matrix(run_dcf_engine(dcf_input()), "wacc_x_exit_multiple")
    vals = [[c.value for c in row] for row in m.cells]
    assert all(c.status is CalcStatus.OK for row in m.cells for c in row)
    assert all(row == sorted(row) for row in vals)  # higher multiple -> higher value


def test_growth_and_margin_sensitivity() -> None:
    r = run_dcf_engine(dcf_input())
    for name in ("revenue_growth_shift", "operating_margin_shift"):
        m = matrix(r, name)
        assert m.cols == ("GORDON_GROWTH", "EXIT_MULTIPLE") and len(m.cells) == 3
        mid = m.cells[1]
        base = r.scenario("BASE")
        assert base is not None and base.gordon is not None and base.exit_multiple is not None
        assert mid[0].value == base.gordon.intrinsic_value_per_share  # shift 0 = the scenario
        assert mid[1].value == base.exit_multiple.intrinsic_value_per_share
    margin = matrix(r, "operating_margin_shift")
    assert [row[0].value for row in margin.cells] == sorted(row[0].value for row in margin.cells)
    grid = matrix(r, "revenue_growth_x_operating_margin")
    assert len(grid.cells) == 3 and all(len(row) == 3 for row in grid.cells)


def test_invalid_sensitivity_cells_are_marked_not_numbers() -> None:
    spec = SensitivitySpec(ScenarioName.BASE, (0.03, 0.08), (0.02, 0.05), (), (0.0, 3.0), ())
    mats, errs = sensitivity(BASE, scenario(), spec)
    assert errs == ()
    g = next(m for m in mats if m.name == "wacc_x_terminal_growth")
    c = g.cells[0][1]  # WACC 3% <= g 5%
    assert c.status is CalcStatus.INVALID_INPUT and c.value is None
    assert "must be greater than terminal growth" in c.reason
    shift = next(m for m in mats if m.name == "revenue_growth_shift")
    assert shift.cells[1][0].status is CalcStatus.INVALID_INPUT and shift.cells[1][0].value is None
    _, errs2 = sensitivity(BASE, scenario(), SensitivitySpec(wacc_values=(math.nan,)))
    assert any("not a finite number" in e for e in errs2)
    _, errs3 = sensitivity(BASE, scenario(), SensitivitySpec(wacc_values=(0.08,) * 26))
    assert any("26 values > 25" in e for e in errs3)
    r = run_dcf_engine(dcf_input(sensitivity=SensitivitySpec(wacc_values=(math.inf,))))
    assert r.calculation_status is CalcStatus.INVALID_INPUT


# ---- 30-31 report serialization and reproducibility --------------------------------------------


def test_report_has_every_required_section_and_serializes() -> None:
    r = run_dcf_engine(dcf_input())
    d = report_to_dict(r)
    for k in ("model_version", "valuation_date", "currency", "data_status", "assumption_status",
              "scenarios", "sensitivity", "lineage", "calculation_status", "validation_errors",
              "limitations", "input_fingerprint", "note"):  # fmt: skip
        assert k in d
    assert d["model_version"] == "dcf-engine-v1.1" and d["assumption_status"] == "UNVALIDATED"
    s0 = d["scenarios"][0]  # type: ignore[index]
    for k in ("forecast", "wacc", "gordon", "exit_multiple", "shares_diluted", "equity_bridge",
              "sbc_disclosure"):  # fmt: skip
        assert k in s0
    for k in ("enterprise_value", "equity_value", "intrinsic_value_per_share",
              "margin_of_safety", "terminal"):  # fmt: skip
        assert k in s0["gordon"]
    text = report_to_json(r)
    assert json.loads(text) == json.loads(json.dumps(d, sort_keys=True))
    assert "NaN" not in text and "Infinity" not in text


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_serializer_refuses_a_non_finite_value_even_if_one_slipped_in(bad: float) -> None:
    corrupted = replace(run_dcf_engine(dcf_input()), market_price=bad)  # cannot happen normally
    with pytest.raises(ValueError):
        report_to_json(corrupted)


def test_deterministic_reproducibility_and_fingerprint() -> None:
    a, b = run_dcf_engine(dcf_input()), run_dcf_engine(dcf_input())
    assert a == b and report_to_json(a) == report_to_json(b)
    assert a.input_fingerprint == input_fingerprint(dcf_input())
    assert input_fingerprint(dcf_input(market_price=41.0)) != a.input_fingerprint
    assert len(a.input_fingerprint) == 64


# ---- 32-33 lineage and PIT metadata ------------------------------------------------------------


def test_lineage_and_provenance_are_carried() -> None:
    r = run_dcf_engine(dcf_input())
    assert r.lineage == PROV.lineage and r.data_status == "PIT_COMPLETE"
    assert r.provenance["source"] == "SYNTHETIC-TEST-DATA"
    assert r.provenance["financials_period_end"] == "2025-12-31"
    assert (r.currency, r.units, r.valuation_date) == ("USD", "USD millions", "2026-03-31")
    empty = run_dcf_engine(dcf_input(provenance=replace(PROV, lineage=())))
    assert "LINEAGE_EMPTY" in empty.flags


@pytest.mark.parametrize(
    ("change", "status", "needle"),
    [
        ({"financials_published_at": AS_OF + timedelta(days=1)}, "PIT_VIOLATION", "future data"),
        ({"assumptions_as_of": AS_OF + timedelta(hours=1)}, "PIT_VIOLATION", "future information"),
        (
            {"financials_period_end": AS_OF.date() + timedelta(days=1)},
            "PIT_VIOLATION",
            "future data",
        ),
        ({"valuation_as_of": datetime(2026, 3, 31, 21)}, "DATA_INVALID", "timezone-aware"),  # noqa: DTZ001
        ({"data_quality": DataQuality.INVALID}, "DATA_INVALID", "INVALID data"),
        ({"currency": ""}, "DATA_INVALID", "currency: MISSING"),
    ],
)
def test_pit_violations_and_bad_metadata_are_invalid(change: dict[str, Any], status: str,
                                                     needle: str) -> None:  # fmt: skip
    r = run_dcf_engine(dcf_input(provenance=replace(PROV, **change)))
    assert r.data_status == status and r.calculation_status is CalcStatus.INVALID_INPUT
    assert any(needle in e for e in r.validation_errors), r.validation_errors


def test_unproven_publication_and_suspect_quality_are_flagged() -> None:
    r = run_dcf_engine(dcf_input(provenance=replace(PROV, financials_published_at=None,
                                                    data_quality=DataQuality.SUSPECT)))  # fmt: skip
    assert r.data_status == "PIT_UNPROVEN" and r.calculation_status is CalcStatus.OK
    assert "DATA_QUALITY_SUSPECT" in r.flags
    assert any(f.startswith("PIT_UNPROVEN") for f in r.flags)
    assert datetime.now(UTC) > AS_OF  # fixture valuation date is in the past


# ---- architecture / scope ----------------------------------------------------------------------


def _imports(path: Path) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
    return found


def test_dcf_engine_is_self_contained_pure_computation() -> None:
    forbidden = {"socket", "ssl", "http", "urllib", "subprocess", "shutil", "sqlite3", "tempfile",
                 "os", "pathlib", "asyncio", "threading", "random"}  # fmt: skip
    files = sorted(PKG.glob("*.py"))
    assert {p.stem for p in files} == {"__init__", "model", "wacc", "forecast", "valuation",
                                       "sensitivity", "report"}  # fmt: skip
    for path in files:
        for mod in _imports(path):
            top = mod.split(".")[0]
            if top == "pqp":
                assert mod.startswith("pqp.valuation.dcf_engine"), (path.name, mod)
            else:
                assert top in sys.stdlib_module_names and top not in forbidden, (path.name, mod)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in ("open", "exec", "eval", "__import__"), path.name


def test_nothing_outside_imports_the_dcf_engine() -> None:
    for path in (ROOT / "src" / "pqp").rglob("*.py"):
        if PKG in path.parents:
            continue
        assert not any(m.startswith("pqp.valuation.dcf_engine") for m in _imports(path)), path
