"""Options intelligence history on PostgreSQL (schema `options`, proposal options_0001; LOCAL
application database only; 2026-12-19). Append-only writes; point-in-time reads: a history
query `as_of=t` returns only snapshots taken at or before t (never later knowledge)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

OPTIONS_REVISION = "options_0001"


def _json(v: Any) -> str:
    return json.dumps(v, default=str, allow_nan=False)


class PgOptionsHistory:
    def __init__(self, engine: Engine) -> None:
        self._e = engine

    def revision(self) -> str | None:
        with self._e.connect() as c:
            exists = c.execute(text("SELECT to_regclass('options.schema_version')")).scalar()
            if exists is None:
                return None
            return c.execute(text("SELECT revision FROM options.schema_version")).scalar()

    def write_underlying(self, report: Mapping[str, Any]) -> bool:
        """One snapshot per (symbol, provider, as_of); a repeat is ignored (idempotent)."""
        iv30 = ((report.get("metrics") or {}).get("iv30") or {}).get("value")
        with self._e.begin() as c:
            row = c.execute(text(
                "INSERT INTO options.underlying_snapshots (as_of, symbol, instrument_id, provider, "
                "status, underlying_price, iv30, metrics, components, flags, rule_version) VALUES "
                "(:as_of, :symbol, :iid, :provider, :status, :price, :iv30, "
                "CAST(:metrics AS jsonb), CAST(:components AS jsonb), :flags, :rule) "
                "ON CONFLICT DO NOTHING RETURNING 1"),
                {"as_of": report["as_of"], "symbol": report["underlying"],
                 "iid": report.get("instrument_id"), "provider": report.get("provider", "-"),
                 "status": report["status"], "price": report.get("underlying_price"),
                 "iv30": iv30, "metrics": _json(report.get("metrics") or {}),
                 "components": _json(report.get("components") or {}),
                 "flags": [str(f)[:48] for f in report.get("flags") or []],
                 "rule": report.get("rule_version", "-")}).first()  # fmt: skip
        return row is not None

    def write_market(self, overview: Mapping[str, Any]) -> bool:
        with self._e.begin() as c:
            row = c.execute(text(
                "INSERT INTO options.market_snapshots (as_of, groups, answers, rule_version) "
                "VALUES (:as_of, CAST(:g AS jsonb), CAST(:a AS jsonb), :r) "
                "ON CONFLICT DO NOTHING RETURNING 1"),
                {"as_of": overview["as_of"], "g": _json(overview.get("groups") or {}),
                 "a": _json(overview.get("answers") or {}),
                 "r": overview.get("rule_version", "-")}).first()  # fmt: skip
        return row is not None

    def iv30_history(self, symbol: str, as_of: datetime, provider: str | None = None
                     ) -> list[tuple[datetime, float]]:  # fmt: skip
        """IV30 known at or before `as_of` (point-in-time), oldest first."""
        sql = (
            "SELECT as_of, iv30 FROM options.underlying_snapshots WHERE symbol = :s "
            "AND as_of <= :t AND iv30 IS NOT NULL"
        )
        params: dict[str, Any] = {"s": symbol, "t": as_of}
        if provider:
            sql += " AND provider = :p"
            params["p"] = provider
        with self._e.connect() as c:
            return [(r[0], float(r[1])) for r in c.execute(text(sql + " ORDER BY as_of"), params)]
