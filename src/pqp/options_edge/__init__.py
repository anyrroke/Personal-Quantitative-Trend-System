"""Options edge scan (design: docs/project/options-edge-and-one-page-research-design.md,
sections 2-4; rule version `edge-v1`, parameters UNVALIDATED).

Pure computation over pqp.options_intel chain snapshots: rich implied volatility per contract,
sell-put win-rate edge (implied vs realised-volatility probability) and deep out-of-the-money
calls. Standard library + pqp.core + pqp.options_intel + itself only: no database, network,
file or provider import. Every output carries UNVERIFIED_SIGNAL and NO_ADVICE."""

RULE_VERSION = "edge-v1"
BASE_FLAGS = ("UNVERIFIED_SIGNAL", "NO_ADVICE")
