"""Phase 9 service layer (WP9-0 / WP9-6): dependency-injected services composing the pure
Phase 5-8 engines behind repository interfaces.

Rules:
* no web framework imports here (FastAPI / Starlette live in `pqp.api` only);
* every result is a `ServiceResult` whose status is the WORST of everything that contributed,
  mapped through the single table in `status_map` - a lower-layer status is kept or worsened,
  never improved;
* runtime repositories are EMPTY (CLAUDE.md hard rule 1: no fabricated market data); with no
  data source a research call returns INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED;
* research only - nothing here places, changes or cancels an order or touches an account.
"""
