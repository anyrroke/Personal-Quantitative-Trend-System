"""Phase 11 section 11 - strategy coordination.

Layer 2 (`signals`): adapters that NORMALIZE the outputs of the existing engines (CTA,
multi-timeframe, options sentiment / IV, DCF valuation) and keep the raw output untouched.
Layer 4 (`consensus`, `conflicts`, `sizing`, `coordinate`, `regime_map`): combine strategy
opportunities with the independent portfolio risk engine (`pqp.portfolio_risk`).
Layer 5 (`simulate`): strategy-to-portfolio what-if.

Everything here is research output and SIMULATED target allocations: nothing places an order or
changes a stored holding. Pure modules: stdlib + pqp.portfolio_risk."""
