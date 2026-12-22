"""Load and validate config/providers.yaml (operational knobs only, never secrets)."""

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from pqp.core.errors import ConfigurationError
from pqp.core.models import DomainModel


class RateLimit(DomainModel):
    calls: int = Field(gt=0)
    per_seconds: float = Field(gt=0)
    persistent: bool = False  # window must survive restarts (daily / monthly quotas)


class RetryPolicy(DomainModel):
    max_attempts: int = Field(default=4, ge=1, le=10)
    base_delay_s: float = Field(default=1.0, gt=0)
    max_delay_s: float = Field(default=60.0, gt=0)
    jitter: bool = True

    def delay(self, attempt: int) -> float:
        """Exponential backoff before retry number `attempt` (1-based), without jitter."""
        return float(min(self.max_delay_s, self.base_delay_s * 2 ** (attempt - 1)))


class Timeouts(DomainModel):
    connect_s: float = Field(default=10.0, gt=0)
    read_s: float = Field(default=30.0, gt=0)


class ProviderConfig(DomainModel):
    code: str
    enabled: bool = False
    adapter: str | None = Field(default=None, pattern=r"^[a-z_][\w.]*:[A-Z]\w*$")
    plan: Literal["free", "paid", "account", "none", "unknown"] = "unknown"
    limit_basis: Literal["documented", "assumed", "observed"] = "assumed"
    rate_limits: tuple[RateLimit, ...] = ()
    retry: RetryPolicy = RetryPolicy()
    timeouts: Timeouts = Timeouts()
    notes: str | None = None


class ProvidersConfig(DomainModel):
    providers: dict[str, ProviderConfig]

    @field_validator("providers")
    @classmethod
    def _codes_match_keys(cls, v: dict[str, ProviderConfig]) -> dict[str, ProviderConfig]:
        for key, cfg in v.items():
            if cfg.code != key:
                raise ValueError(f"provider key {key!r} != code {cfg.code!r}")
        return v

    def get(self, code: str) -> ProviderConfig:
        try:
            return self.providers[code]
        except KeyError:
            raise ConfigurationError(f"provider {code!r} is not configured") from None


class _RawFile(DomainModel):
    defaults: dict[str, Any] = Field(default_factory=dict)
    providers: dict[str, dict[str, Any]]

    @model_validator(mode="after")
    def _known_defaults(self) -> "_RawFile":
        unknown = set(self.defaults) - {"retry", "timeouts"}
        if unknown:
            raise ValueError(f"unknown defaults: {sorted(unknown)}")
        return self


def load_providers_config(path: Path) -> ProvidersConfig:
    try:
        raw = _RawFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        providers = {
            code: ProviderConfig.model_validate({**raw.defaults, **body, "code": code})
            for code, body in raw.providers.items()
        }
        return ProvidersConfig(providers=providers)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise ConfigurationError(f"invalid provider config {path}: {exc}") from exc
