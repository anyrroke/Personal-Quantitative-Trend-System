"""Provider adapters and the contract they implement. Business code depends only on
`base` (interfaces) and `registry`; never on a vendor module."""

from pqp.market_data.providers.base import (
    BarsRequest,
    Capability,
    CapabilitySpec,
    FetchResult,
    Provider,
    ProviderDescriptor,
    ProviderHealth,
    RawBatch,
    RawEnvelope,
    SymbolRef,
)
from pqp.market_data.providers.registry import Availability, ProviderRegistry

__all__ = [
    "Availability",
    "BarsRequest",
    "Capability",
    "CapabilitySpec",
    "FetchResult",
    "Provider",
    "ProviderDescriptor",
    "ProviderHealth",
    "ProviderRegistry",
    "RawBatch",
    "RawEnvelope",
    "SymbolRef",
]
