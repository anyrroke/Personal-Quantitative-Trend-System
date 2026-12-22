"""Application settings loaded from environment variables / .env."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from pqp.core.errors import MissingCredentialsError


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # Runtime application login: must be the least-privilege role (APP_DB_ROLE, pqp_app).
    database_url: SecretStr | None = None
    # Owner login: Alembic migrations and approved maintenance (adjusted-apply/rollback) only.
    migration_database_url: SecretStr | None = None
    app_db_role: str = "pqp_app"
    # Separate database for integration tests; they refuse to run against DATABASE_URL.
    test_database_url: SecretStr | None = None
    # Tests only: a superuser login on the *_test database, used inside rolled-back
    # transactions to exercise role-based permissions (e.g. CONFIRMED_REAL reviews).
    test_superuser_url: SecretStr | None = None

    longport_app_key: SecretStr | None = None
    longport_app_secret: SecretStr | None = None
    longport_access_token: SecretStr | None = None

    ib_host: str = "127.0.0.1"
    ib_port: int = 7497
    ib_client_id: int = 1
    # IBKR connection method for market data: "tws" (TWS / IB Gateway socket, needs the
    # ib_async extra) or "web" (Client Portal Web API through a locally running gateway).
    ib_backend: str = "tws"
    ib_web_api_url: str = "https://localhost:5000/v1/api"
    # Delayed / frozen data is requested only when explicitly allowed (market data type).
    ib_market_data_type: int = 1

    # RockFlow MCP (Phase 3C: interface only, real connection NOT authorized). Deliberately NO
    # token setting: RockFlow's OAuth 2.1 token also authorizes trading, so it must never be
    # loaded by the core runtime (see docs/audits/phase-3c/README.md, security assessment).
    rockflow_mcp_url: str = "https://mcp.rockflow.ai"

    fmp_api_key: SecretStr | None = None
    # options data (2026-12-19): ORATS token goes in the request URL (?token=) - redacted in
    # raw envelopes and logs. Cboe's adapter uses the free delayed-quote feed (no key); this
    # field stays reserved for a possible future paid All Access/DataShop integration and is
    # not read by pqp.market_data.providers.cboe.
    orats_token: SecretStr | None = None
    # R9 free / free-plan providers (2026-12-19); empty -> BLOCKED_CREDENTIALS, nothing sent
    tiingo_api_key: SecretStr | None = None
    massive_api_key: SecretStr | None = None
    bls_api_key: SecretStr | None = None  # optional: v1 works without (25 queries / day)
    bea_api_key: SecretStr | None = None
    cboe_api_key: SecretStr | None = None  # reserved; not used by the current free-feed adapter
    alphavantage_api_key: SecretStr | None = None
    fred_api_key: SecretStr | None = None
    sec_user_agent: str | None = None
    # cross-source price check (2026-12-19): free plans of Tradier, Twelve Data, Finnhub, Alpaca
    tradier_token: SecretStr | None = None
    # sandbox = free developer token, quotes delayed 15 min; production = brokerage token
    tradier_env: Literal["sandbox", "production"] = "sandbox"
    twelvedata_api_key: SecretStr | None = None
    finnhub_api_key: SecretStr | None = None
    alpaca_api_key_id: SecretStr | None = None
    alpaca_api_secret: SecretStr | None = None
    # Perplexity Search API (paid per request): real-time web news, never a price source
    perplexity_api_key: SecretStr | None = None

    def missing(self, *fields: str) -> list[str]:
        """Return env var names of the given fields that are unset or blank."""
        result = []
        for name in fields:
            value = getattr(self, name)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value is None or (isinstance(value, str) and not value.strip()):
                result.append(name.upper())
        return result

    def require(self, component: str, *fields: str) -> None:
        """Raise MissingCredentialsError if any of the given fields is unset."""
        if missing := self.missing(*fields):
            raise MissingCredentialsError(component, missing)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
