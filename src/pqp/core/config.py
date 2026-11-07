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

    database_url: SecretStr | None = None
    # Separate database for integration tests; they refuse to run against DATABASE_URL.
    test_database_url: SecretStr | None = None

    longport_app_key: SecretStr | None = None
    longport_app_secret: SecretStr | None = None
    longport_access_token: SecretStr | None = None

    ib_host: str = "127.0.0.1"
    ib_port: int = 7497
    ib_client_id: int = 1

    fmp_api_key: SecretStr | None = None
    alphavantage_api_key: SecretStr | None = None
    fred_api_key: SecretStr | None = None
    sec_user_agent: str | None = None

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
