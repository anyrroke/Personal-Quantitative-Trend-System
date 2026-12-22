"""Apply the retention policy now (also applied automatically at every server start):

    PQP_API_APP_DATABASE_URL=... uv run python -m pqp.runtime.retention

Only each owner's items older than PQP_API_RETENTION_MAX_AGE_DAYS or beyond the newest
PQP_API_RETENTION_MAX_ITEMS_PER_OWNER are removed; active jobs are never removed; no job is
recovered or failed (safe while the server is running)."""

from __future__ import annotations

import sys

from pqp.api.config import load_api_config
from pqp.core.errors import ConfigurationError
from pqp.runtime import build_persistent_container


def main() -> int:
    try:
        container = build_persistent_container(load_api_config(), startup=False)
    except ConfigurationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    policy = container.services.maintenance.policy
    reports = container.services.maintenance.purge_all()
    total = sum(r.reports + r.jobs + r.runs for r in reports)
    print(f"retention (max {policy.max_age_days} days, {policy.max_items_per_owner} items/owner): "
          f"removed {total} item(s) for {len(reports)} owner(s)")  # fmt: skip
    families, toks = container.auth.purge_dead_sessions()
    print(f"auth: removed {families} dead session family(ies), {toks} token(s); events kept")
    for c in container.on_shutdown:
        c()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
