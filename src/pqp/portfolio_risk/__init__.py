"""Phase 11 institutional portfolio risk engine (Layer 3 + Layer 5, pure computation).

Portfolio data, exposure, risk (volatility, VaR / ES, contributions, drawdown, concentration),
stress tests, factor risk, risk budgets, optimisation, options risk, what-if simulation and the
configurable regime-to-risk mapping.

Depends only on the standard library, `pqp.riskmodel.linalg` / `pca_model` and
`pqp.options_intel.bs`: no database, network, files, broker or strategy signal (architecture
test). The risk numbers never depend on any strategy's buy / sell signal. Every result is
research for a human decision - nothing is ordered, rebalanced or written to a real account.
"""
