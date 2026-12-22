"""Central logging configuration.

Defaults (unchanged): human-readable lines on stderr. Phase 10-L adds, opt-in:
* `json_format=True`: one JSON object per line (ts in UTC ISO-8601, level, logger, message);
* `log_file=...`: a size-rotated file (RotatingFileHandler, permissions 0600);
* a redaction filter, ALWAYS installed: passwords, tokens, API keys, Authorization / Cookie
  values and credentials inside URLs are replaced by "***" before any handler sees them.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s | %(message)s"

_KEYS = (
    r"password|passwd|pwd|secret|token|api[_-]?key|app[_-]?key|app[_-]?secret"
    r"|pqp_access|pqp_refresh|private[_-]?key"
)
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    # whole Authorization / Cookie header values (e.g. "Authorization: Bearer <token>")
    (
        re.compile(r"(?i)\b(?P<k>authorization|set-cookie|cookie)(?P<sep>\s*:\s*)[^\r\n]*"),
        r"\g<k>\g<sep>***",
    ),
    # scheme://user:password@host - up to the LAST "@" of the token, so passwords containing
    # "/" or "@" are fully hidden
    (re.compile(r"(?P<s>[a-zA-Z][a-zA-Z0-9+.-]*://)[^\s:/@]+:\S*@"), r"\g<s>***:***@"),
    # key=value / key: value / "key": "value" for secret-looking keys, also with a prefix
    # (PGPASSWORD=..., db_password=..., refresh_token=...)
    (
        re.compile(
            rf"(?i)(?P<k>[A-Za-z_]*(?:{_KEYS}))(?P<q>[\"']?)(?P<sep>\s*[=:]\s*)"
            r"(?P<v>\"[^\"]*\"|'[^']*'|[^\s,;&}\]]+)"
        ),
        r"\g<k>\g<q>\g<sep>***",
    ),
    # Bearer tokens
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer ***"),
)


def redact(text: str) -> str:
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    """Rewrites the rendered message (and exception text) with secrets removed."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format string must not break logging
            message = str(record.msg)
        record.msg, record.args = redact(message), None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


class PrivateRotatingFileHandler(RotatingFileHandler):
    """Every file it opens - including each new file after rotation - is owner-only (0600)."""

    def _open(self):  # type: ignore[no-untyped-def]
        stream = super()._open()
        os.chmod(self.baseFilename, 0o600)
        return stream

    def doRollover(self) -> None:
        super().doRollover()
        for i in range(1, self.backupCount + 1):
            rotated = f"{self.baseFilename}.{i}"
            if os.path.exists(rotated):
                os.chmod(rotated, 0o600)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_text:
            out["exception"] = record.exc_text
        return json.dumps(out, ensure_ascii=False)


def configure_logging(
    level: str = "INFO",
    *,
    json_format: bool = False,
    log_file: str | os.PathLike[str] | None = None,
    max_bytes: int = 10 * 1024 * 1024,
    backup_count: int = 5,
) -> None:
    formatter: logging.Formatter = JsonFormatter() if json_format else logging.Formatter(LOG_FORMAT)
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.touch(mode=0o600, exist_ok=True)
        os.chmod(path, 0o600)
        handlers.append(
            PrivateRotatingFileHandler(path, maxBytes=max_bytes, backupCount=backup_count)
        )
    redactor = RedactingFilter()
    for h in handlers:
        h.setFormatter(formatter)
        h.addFilter(redactor)
    root = logging.getLogger("pqp")
    root.handlers[:] = handlers
    root.setLevel(level)
    root.propagate = False
    # third-party output (uvicorn, starlette, sqlalchemy ...) goes through these handlers
    for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access"):
        for h in logging.getLogger(name).handlers:
            if not any(isinstance(f, RedactingFilter) for f in h.filters):
                h.addFilter(redactor)
