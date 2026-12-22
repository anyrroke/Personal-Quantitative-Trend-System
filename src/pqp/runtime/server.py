"""ASGI entry point for long-running local operation:
`uvicorn pqp.runtime.server:app --host 127.0.0.1 --no-proxy-headers`.

Built lazily on first attribute access, so importing this module reads no settings and opens no
connection."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from pqp.api.app import create_app
from pqp.api.config import load_api_config
from pqp.core.logging import configure_logging
from pqp.runtime import build_runtime_container


@lru_cache(maxsize=1)
def get_app() -> FastAPI:
    # PQP_LOG_FILE (rotated, 0600) and PQP_LOG_JSON=1 are set by scripts/pqp-start.sh
    configure_logging(
        os.environ.get("PQP_LOG_LEVEL", "INFO"),
        json_format=os.environ.get("PQP_LOG_JSON") == "1",
        log_file=os.environ.get("PQP_LOG_FILE") or None,
    )
    app = create_app(build_runtime_container(load_api_config()))
    dist = os.environ.get("PQP_WEB_DIST")
    if dist:  # same-origin web UI (built React app); API routes are registered first
        mount_web_ui(app, Path(dist))
    return app


def mount_web_ui(app: FastAPI, dist: Path) -> None:
    if not (dist / "index.html").is_file():
        raise RuntimeError("PQP_WEB_DIST does not contain a built web UI (index.html)")
    app.mount("/", StaticFiles(directory=dist, html=True), name="web")


def __getattr__(name: str) -> FastAPI:
    if name == "app":
        return get_app()
    raise AttributeError(name)
