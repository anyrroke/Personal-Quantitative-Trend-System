"""Shared helpers for the Phase 3C tests (SYNTHETIC data; fake credentials never real)."""

import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import Any, TypeVar

from pydantic import SecretStr

from pqp.core.config import Settings
from pqp.core.enums import AssetType, VerificationStatus
from pqp.market_data.providers.base import SymbolRef

T = TypeVar("T")
NOW = datetime(2026, 11, 20, 15, 0, 5, tzinfo=UTC)  # a Friday, 10:00:05 New York


def run(coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def settings(**kw: Any) -> Settings:
    base: dict[str, Any] = dict(longport_app_key=SecretStr("zz-key"),
                                longport_app_secret=SecretStr("zz-secret"),
                                longport_access_token=SecretStr("zz-token"))  # fmt: skip
    base.update(kw)
    return Settings(_env_file=None, **base)  # type: ignore[call-arg]


def ref(symbol: str, iid: int = 1, asset: AssetType = AssetType.STOCK, **attrs: Any) -> SymbolRef:
    return SymbolRef(instrument_id=iid, vendor_symbol=symbol, asset_type=asset,
                     verification=VerificationStatus.UNVERIFIED, attributes=attrs)  # fmt: skip


async def no_wait(_: float) -> None:
    await asyncio.sleep(0)
