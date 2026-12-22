"""Provider error taxonomy. Adapters translate vendor exceptions / HTTP codes into these,
so retry, health and fallback logic never inspect vendor-specific errors."""

from typing import ClassVar

from pqp.core.enums import ProviderState
from pqp.core.errors import PQPError


class ProviderError(PQPError):
    retryable: ClassVar[bool] = False
    # How this error is reported in dq.provider_status.
    state: ClassVar[ProviderState] = ProviderState.ERROR

    def __init__(self, source: str, message: str) -> None:
        self.source = source
        super().__init__(f"{source}: {message}")


class ProviderUnavailableError(ProviderError):
    """Network failure, timeout, 5xx. Retried with backoff."""

    retryable = True
    state = ProviderState.UNREACHABLE


class RateLimitedError(ProviderError):
    """Vendor said slow down (429 / quota). Retried after `retry_after` seconds if given."""

    retryable = True
    state = ProviderState.RATE_LIMITED

    def __init__(self, source: str, message: str, retry_after: float | None = None) -> None:
        self.retry_after = retry_after
        super().__init__(source, message)


class QuotaExhaustedError(RateLimitedError):
    """A daily / monthly plan quota is used up; retrying before the window resets is futile."""

    retryable = False


class AuthenticationError(ProviderError):
    """Credentials rejected."""

    state = ProviderState.MISSING_CREDENTIALS


class PermissionDeniedError(ProviderError):
    """Credentials valid but the account lacks the entitlement (e.g. US real-time quotes)."""

    state = ProviderState.NO_PERMISSION


class NotSupportedError(ProviderError):
    """Request outside the provider's declared capabilities (interval, asset type, depth)."""

    state = ProviderState.NOT_IMPLEMENTED


class SymbolNotFoundError(ProviderError):
    """Vendor does not know the symbol. Feeds back into mapping verification (FAILED)."""


class DataFormatError(ProviderError):
    """Response did not match the expected schema (vendor changed its API)."""


class SdkNotInstalledError(ProviderError):
    """Optional vendor SDK extra is not installed."""

    state = ProviderState.NOT_IMPLEMENTED
