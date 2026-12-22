"""News intelligence (Phase 3E / news line, 2026-12-12): vendor-neutral article model,
normalisation, rule-based classification and symbol association, de-duplication across
providers (reprints are LINKED, never deleted), quality / freshness assessment, an in-memory
store and a collector. Vendor adapters live in pqp.market_data.providers (news_*.py).

Hard rules: the collection time is never used as the publication time; sentiment is only what a
provider supplied (otherwise NOT_AVAILABLE) and is never a trading signal; no article body is
fetched or stored beyond what the provider's API returns (summaries / headlines + links)."""
