"""Provider registry: discovers adapters from config and hands out providers by capability.

Business code asks for "who can give me 1d bars for an INDEX" - never for a vendor by name.
Adapter modules must not import their vendor SDK at module import time (import it inside
methods), so descriptors stay readable when the SDK extra is not installed.
"""

import importlib
import importlib.util
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pqp.core.config import Settings
from pqp.core.enums import AssetType, Interval
from pqp.core.errors import ConfigurationError
from pqp.market_data.providers.base import Capability, Provider, ProviderDescriptor
from pqp.market_data.providers.config import ProvidersConfig
from pqp.market_data.providers.errors import SdkNotInstalledError


class Availability(StrEnum):
    AVAILABLE = "AVAILABLE"
    DISABLED = "DISABLED"
    NO_ADAPTER = "NO_ADAPTER"
    SDK_MISSING = "SDK_MISSING"
    MISSING_CREDENTIALS = "MISSING_CREDENTIALS"


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    code: str
    availability: Availability
    descriptor: ProviderDescriptor | None
    detail: str = ""


def _load_adapter(path: str) -> type[Provider]:
    module_name, _, class_name = path.partition(":")
    try:
        cls = getattr(importlib.import_module(module_name), class_name)
    except (ImportError, AttributeError) as exc:
        raise ConfigurationError(f"cannot load adapter {path}: {exc}") from exc
    if not (isinstance(cls, type) and issubclass(cls, Provider)):
        raise ConfigurationError(f"adapter {path} is not a Provider subclass")
    return cls


class ProviderRegistry:
    def __init__(self, config: ProvidersConfig, settings: Settings) -> None:
        self.config = config
        self.settings = settings
        self._classes: dict[str, type[Provider]] = {}

    def adapter_class(self, code: str) -> type[Provider] | None:
        cfg = self.config.get(code)
        if cfg.adapter is None:
            return None
        if code not in self._classes:
            cls = _load_adapter(cfg.adapter)
            if cls.descriptor.code != code:
                raise ConfigurationError(
                    f"adapter {cfg.adapter} declares code {cls.descriptor.code!r}, "
                    f"configured as {code!r}"
                )
            self._classes[code] = cls
        return self._classes[code]

    def status(self, code: str) -> ProviderStatus:
        cfg = self.config.get(code)
        if not cfg.enabled:
            # Disabled adapters are never imported, so they cannot break anything else.
            return ProviderStatus(code, Availability.DISABLED, None, "disabled in config")
        cls = self.adapter_class(code)
        descriptor = cls.descriptor if cls else None
        if cls is None or descriptor is None:
            return ProviderStatus(code, Availability.NO_ADAPTER, None, "no adapter configured")
        if descriptor.sdk_module and importlib.util.find_spec(descriptor.sdk_module) is None:
            return ProviderStatus(
                code, Availability.SDK_MISSING, descriptor,
                f"install the SDK extra providing {descriptor.sdk_module!r}",
            )  # fmt: skip
        if missing := self.settings.missing(*descriptor.credentials):
            return ProviderStatus(
                code, Availability.MISSING_CREDENTIALS, descriptor, f"set {', '.join(missing)}"
            )
        return ProviderStatus(code, Availability.AVAILABLE, descriptor)

    def statuses(self) -> list[ProviderStatus]:
        return [self.status(code) for code in self.config.providers]

    def candidates(
        self,
        capability: Capability,
        asset_type: AssetType | None = None,
        interval: Interval | None = None,
    ) -> list[str]:
        """Available providers declaring support - unordered; ordering is the priority
        resolver's job (pqp.market_data.priority)."""
        return [
            s.code
            for s in self.statuses()
            if s.availability is Availability.AVAILABLE
            and s.descriptor is not None
            and s.descriptor.supports(capability, asset_type, interval)
        ]

    def create(self, code: str, **adapter_options: Any) -> Provider:
        """Instantiate an available provider; raises with the exact reason otherwise.

        Every status check (disabled, no adapter, SDK, credentials) runs BEFORE the adapter
        class is touched, so options can never bypass them. `adapter_options` (shared rate
        limiter, retry policy, timeouts, transport for tests) go to the constructor only."""
        status = self.status(code)
        if status.availability is Availability.MISSING_CREDENTIALS:
            assert status.descriptor is not None
            self.settings.require(status.descriptor.display_name, *status.descriptor.credentials)
        if status.availability is Availability.SDK_MISSING:
            raise SdkNotInstalledError(code, status.detail)
        if status.availability is not Availability.AVAILABLE:
            raise ConfigurationError(f"provider {code!r} unavailable: {status.detail}")
        cls = self.adapter_class(code)
        assert cls is not None
        return cls(self.settings, **adapter_options)
