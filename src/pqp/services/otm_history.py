"""Point-in-time snapshot history for the Deep OTM scanner (otm-scan-v1).

Isolated from the platform database on purpose: nothing here touches PostgreSQL. By default the
history lives in process memory only (lost on restart). When PQP_OTM_HISTORY_DIR is set, each
underlying's sessions are also kept in `<dir>/<SYMBOL>.json` (a local research cache, not the
platform's historical data; delete the folder to forget it).

One entry per New York session date and contract: the latest snapshot of that session wins.
`before(session)` returns only sessions strictly earlier than `session`, newest first, so a
scan never sees its own or a later session (no look-ahead)."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Iterable, Mapping
from datetime import date
from pathlib import Path

from pqp.options_edge.otm import HistoryPoint, OtmRow

log = logging.getLogger(__name__)
MAX_SESSIONS = 30
SAFE = re.compile(r"^[A-Z0-9.\-^_]{1,16}$")


def default_dir() -> Path | None:
    env = os.environ.get("PQP_OTM_HISTORY_DIR")
    return Path(env) if env else None


class OtmHistory:
    def __init__(self, directory: Path | None = None) -> None:
        self._dir = directory
        self._lock = threading.Lock()
        self._mem: dict[str, dict[date, dict[str, HistoryPoint]]] = {}

    @property
    def persistent(self) -> bool:
        return self._dir is not None

    def _file(self, symbol: str) -> Path | None:
        if self._dir is None or not SAFE.match(symbol):
            return None
        return self._dir / f"{symbol.replace('^', '_')}.json"

    def _load(self, symbol: str) -> dict[date, dict[str, HistoryPoint]]:
        if symbol in self._mem:
            return self._mem[symbol]
        out: dict[date, dict[str, HistoryPoint]] = {}
        f = self._file(symbol)
        if f is not None and f.exists():
            try:
                raw = json.loads(f.read_text())
                for s, rows in raw.items():
                    d = date.fromisoformat(s)
                    out[d] = {k: HistoryPoint(d, v.get("volume"), v.get("open_interest"),
                                              v.get("iv")) for k, v in rows.items()}  # fmt: skip
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("otm history %s unreadable: %s", f, exc)
        self._mem[symbol] = out
        return out

    def record(self, symbol: str, session: date, rows: Iterable[OtmRow]) -> None:
        with self._lock:
            book = self._load(symbol)
            book[session] = {r.contract: HistoryPoint(session, r.volume, r.open_interest, r.iv)
                             for r in rows}  # fmt: skip
            for old in sorted(book)[:-MAX_SESSIONS]:
                del book[old]
            f = self._file(symbol)
            if f is None:
                return
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                data = {d.isoformat(): {k: {"volume": p.volume, "open_interest": p.open_interest,
                                            "iv": p.iv} for k, p in pts.items()}
                        for d, pts in book.items()}  # fmt: skip
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps(data))
                tmp.replace(f)
            except OSError as exc:
                log.warning("otm history %s not written: %s", f, exc)

    def before(self, symbol: str, session: date) -> list[Mapping[str, HistoryPoint]]:
        with self._lock:
            book = self._load(symbol)
            return [book[d] for d in sorted(book, reverse=True) if d < session]

    def series(self, symbol: str, contract: str, session: date) -> list[HistoryPoint]:
        """Earlier sessions of one contract, oldest first (for the detail view)."""
        return [h[contract] for h in reversed(self.before(symbol, session)) if contract in h]


__all__ = ["MAX_SESSIONS", "OtmHistory", "default_dir"]
