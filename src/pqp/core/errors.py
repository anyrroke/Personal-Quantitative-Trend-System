"""Platform-wide exception hierarchy."""

from collections.abc import Iterable


class PQPError(Exception):
    """Base class for all platform errors."""


class ConfigurationError(PQPError):
    """Invalid or incomplete configuration."""


class MissingCredentialsError(ConfigurationError):
    """Required credentials are not configured.

    The message always names the environment variables to set, never their values.
    """

    def __init__(self, component: str, env_vars: Iterable[str]) -> None:
        self.component = component
        self.env_vars = tuple(env_vars)
        super().__init__(
            f"{component}: missing credentials, set {', '.join(self.env_vars)} "
            "in the environment or .env (see .env.example)"
        )
