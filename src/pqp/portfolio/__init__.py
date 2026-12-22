"""Phase 8 Portfolio & Risk (pure computation, `portfolio-v1`, parameters UNVALIDATED).

Portfolio analysis, risk engine (volatility, liquidity, concentration, drawdown, correlation),
risk-limit checks and portfolio risk level (E-06), portfolio optimisation (target-weight
suggestions), position-size and stop suggestions, risk & counter-evidence assessment (R-7, R-8)
and adapters reading Phase 5 / 6 / 7 outputs as plain data.

Depends only on the standard library and pqp.core: no database, network, files, broker or
account. Every output is a suggestion for a human decision - nothing places, cancels or changes
an order (CLAUDE.md 10.5).
"""
