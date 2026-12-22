"""API configuration (non-secret except the optional bootstrap password HASH, kept as
SecretStr). Values never appear in responses."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from pqp.core.config import get_settings


class ApiConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    app_env: Literal["dev", "test", "prod"] = "dev"
    request_timeout_seconds: float = Field(10.0, gt=0, le=300)
    ws_heartbeat_seconds: float = Field(15.0, gt=0, le=300)
    ws_max_topics: int = Field(100, ge=1, le=1000)
    access_ttl_seconds: int = Field(600, ge=60, le=3600)
    refresh_ttl_seconds: int = Field(7 * 24 * 3600, ge=3600, le=30 * 24 * 3600)
    login_max_failures: int = Field(5, ge=1, le=100)
    login_window_seconds: int = Field(900, ge=10, le=86400)
    login_max_failures_per_user: int = Field(15, ge=1, le=1000)  # across all clients
    # WebSocket Origin allow-list (scheme://host[:port]); empty = same host as the request only
    ws_allowed_origins: tuple[str, ...] = ()
    max_body_bytes: int = Field(1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    run_concurrency: int = Field(4, ge=1, le=64)  # concurrent research:run requests
    bootstrap_username: str | None = None
    bootstrap_password_hash: SecretStr | None = None
    bootstrap_permissions: tuple[str, ...] = ("research:read", "research:run")
    # WP10-3: isolated local application database (persistent auth + owner-scoped records).
    # None = in-memory stores (development / tests only; refused when app_env == "prod").
    app_database_url: SecretStr | None = None
    # P10-FIX-02: the expected application database name; the URL must name exactly it
    app_database_name: str | None = None
    # only for the Docker Compose network (host "db"); never a remote server
    app_database_allow_container_host: bool = False
    retention_max_age_days: int = Field(180, ge=1, le=3650)
    retention_max_items_per_owner: int = Field(500, ge=1, le=100_000)
    stale_job_minutes: int = Field(30, ge=1, le=1440)


class _ApiEnv(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PQP_API_", env_file=".env", extra="ignore")

    request_timeout_seconds: float = 10.0
    ws_heartbeat_seconds: float = 15.0
    # R9: session lifetimes were not read from the environment (defaults always applied);
    # bounds are enforced by ApiConfig (access 60..3600 s, refresh 1 h..30 d)
    access_ttl_seconds: int = 600
    refresh_ttl_seconds: int = 7 * 24 * 3600
    bootstrap_username: str | None = None
    bootstrap_password_hash: SecretStr | None = None
    app_database_url: SecretStr | None = None
    app_database_url_file: str | None = None  # Docker secrets convention (*_FILE)
    app_database_name: str | None = None
    allow_container_app_db: bool = False
    retention_max_age_days: int = 180
    retention_max_items_per_owner: int = 500
    stale_job_minutes: int = 30


def _secret_from_file(path: str | None) -> SecretStr | None:
    if not path:
        return None
    try:
        value = Path(path).read_text().strip()
    except OSError as exc:  # never echo the content
        raise ValueError(f"cannot read secret file {path}: {type(exc).__name__}") from exc
    return SecretStr(value) if value else None


def load_api_config() -> ApiConfig:
    """Runtime configuration from the environment (APP_ENV from the core settings)."""
    env = _ApiEnv()
    return ApiConfig(
        app_env=get_settings().app_env,
        request_timeout_seconds=env.request_timeout_seconds,
        ws_heartbeat_seconds=env.ws_heartbeat_seconds,
        access_ttl_seconds=env.access_ttl_seconds,
        refresh_ttl_seconds=env.refresh_ttl_seconds,
        bootstrap_username=env.bootstrap_username,
        bootstrap_password_hash=env.bootstrap_password_hash,
        app_database_url=env.app_database_url or _secret_from_file(env.app_database_url_file),
        app_database_allow_container_host=env.allow_container_app_db,
        app_database_name=env.app_database_name,
        retention_max_age_days=env.retention_max_age_days,
        retention_max_items_per_owner=env.retention_max_items_per_owner,
        stale_job_minutes=env.stale_job_minutes,
    )
