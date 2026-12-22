"""Market-wide options intelligence (2026-12-19): deterministic, pure computation.

Depends only on the standard library and pqp.core - no database, network, file or provider
access (architecture test). Every metric states its formula, inputs, assumptions and a
confidence; model quantities (Black-Scholes Greeks, dealer gamma) are labelled as models /
positioning proxies, never as observed facts. No score or probability comes from an LLM."""
