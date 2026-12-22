"""ASGI entry point for uvicorn: `uv run uvicorn pqp.api.main:app`.

The application is built lazily on first attribute access (module `__getattr__`), so importing
this module has no side effects (no settings / environment read, no wiring).

Client addresses (used by login rate limiting and the audit log) come from the ASGI peer.
Forwarded headers must not be trusted implicitly: run uvicorn with `--no-proxy-headers`, or,
behind the reverse proxy, with `--forwarded-allow-ips=<the proxy address>` set explicitly.
Rate limiting additionally caps failures per username across all clients."""

from __future__ import annotations

from functools import lru_cache

from fastapi import FastAPI

from pqp.api.app import create_app
from pqp.api.config import load_api_config
from pqp.api.container import build_container


@lru_cache(maxsize=1)
def get_app() -> FastAPI:
    return create_app(build_container(load_api_config()))


def __getattr__(name: str) -> FastAPI:
    if name == "app":
        return get_app()
    raise AttributeError(name)
