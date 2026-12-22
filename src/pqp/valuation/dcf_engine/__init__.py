"""Standalone 10-year FCFF DCF valuation engine (`dcf-engine-v1`, assumptions UNVALIDATED).

Pure, deterministic computation on explicitly supplied inputs: no data source, network, database,
file, LLM or trading dependency, and no link to Phase 5 signals, Phase 7 back-tests or a risk
engine. It does not change the existing Phase 6 valuation path (`pqp.valuation.dcf`, `report`).

Entry point: `run_dcf_engine(DCFInput) -> DCFReport` (see `report.py`); building blocks in
`model.py` (inputs, validation, PIT metadata), `wacc.py`, `forecast.py`, `valuation.py`
(terminal values, EV -> equity -> per share, scenarios) and `sensitivity.py`.
"""

from pqp.valuation.dcf_engine.model import MODEL_VERSION as MODEL_VERSION
from pqp.valuation.dcf_engine.report import run_dcf_engine as run_dcf_engine
