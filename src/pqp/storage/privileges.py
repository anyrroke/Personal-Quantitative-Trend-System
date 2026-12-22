"""Database role model and table privileges (reviewed matrix; rendered into
docs/migrations/0004/grants.sql by scripts/gen_migration_0004.py).

Roles:
- OWNER (`pqp`): owns every object; runs migrations and the approved maintenance
  operations (apply/rollback need ALTER TABLE on md.bars). Being the owner it can disable
  triggers, so its credentials are never given to the running application.
- APP (`pqp_app`): the runtime account (ingestion, registry, admission reads). Least
  privilege: no DDL, no TRUNCATE, no UPDATE/DELETE on append-only or audit tables, no
  write access to reviews, rule sets or maintenance audit rows.
- REVIEWER (`pqp_reviewer`, NOLOGIN): granted to personal reviewer logins; the only role
  that may record reviews, and the only one whose members may record CONFIRMED_REAL.
"""

from typing import Final

OWNER: Final = "pqp"
APP: Final = "pqp_app"
REVIEWER: Final = "pqp_reviewer"

SCHEMAS: Final = ("ref", "raw", "md", "fund", "macro", "dq", "curated")

R = ("SELECT",)
RI = ("SELECT", "INSERT")
RIU = ("SELECT", "INSERT", "UPDATE")
RIUD = ("SELECT", "INSERT", "UPDATE", "DELETE")

# Every table and view in SCHEMAS must appear here (unit test). Nothing else is granted:
# no TRUNCATE, REFERENCES or TRIGGER to anyone but the owner.
APP_PRIVILEGES: Final[dict[str, tuple[str, ...]]] = {
    # reference data; DELETE only where InstrumentRegistry.delete removes a mistaken entry
    "ref.data_sources": R,
    "ref.exchanges": R,
    "ref.source_priority": R,
    "ref.instruments": RIUD,
    "ref.symbol_mappings": RIUD,
    "ref.instrument_identifiers": RIUD,
    "ref.symbol_history": RIUD,
    "ref.listing_periods": RIUD,
    "ref.instrument_relations": RIU,
    "ref.derivative_contracts": RIU,
    "ref.watchlists": RIU,
    "ref.watchlist_members": RIU,
    "ref.corporate_actions": RIU,
    "ref.registry_events": RI,
    # raw / normalized market data
    "raw.payloads": RI,
    "md.bars": RIU,  # never DELETE; quality writes guarded by MD_BARS_WRITE_LOCK
    "md.bar_revisions": RI,  # written by the md.bars revision trigger (runs as the invoker)
    "md.quotes": RIU,
    "md.trades": RIU,
    "md.order_book_snapshots": RIU,
    "fund.filings": RIU,
    "fund.financial_facts": RIU,
    "macro.series": RIU,
    "macro.observations": RIU,
    "curated.bars": RIUD,  # recomputable selection layer
    "curated.latest_quotes": RIUD,
    "curated.v_bar_admission": R,
    # data quality: append-only results
    "dq.provider_status": RI,
    "dq.events": RI,
    "dq.cross_validations": RI,
    "dq.quality_scores": RI,
    # migration 0004: human decisions and maintenance audit are not the app's to write
    "dq.reviews": R,
    "dq.rule_sets": R,
    "dq.admission_manifests": RI,
    "dq.maintenance_runs": R,
    "dq.status_snapshot_rows": R,
}

REVIEWER_PRIVILEGES: Final[dict[str, tuple[str, ...]]] = {
    "ref.data_sources": R,  # needed by the evidence trigger (runs as the invoker)
    "ref.instruments": R,
    "md.bars": R,
    "dq.events": R,
    "dq.rule_sets": R,
    "dq.reviews": RI,
    "curated.v_bar_admission": R,
}

# Tables created by migration 0004 (proposal) and the revision that creates them.
PENDING_0004: Final = (
    "dq.reviews",
    "dq.rule_sets",
    "dq.admission_manifests",
    "dq.maintenance_runs",
    "dq.status_snapshot_rows",
    "curated.v_bar_admission",
)
