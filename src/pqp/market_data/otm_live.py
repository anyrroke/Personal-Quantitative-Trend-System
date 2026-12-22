"""Live option chain for the Deep OTM scanner (otm-scan-v1): Cboe's free delayed feed first
(vendor IV + Greeks + OI + bid / ask in one request), Yahoo as the fallback (vendor IV, Greeks
MODEL_COMPUTED from it). Both are keyless public read-only feeds; nothing is bought, no order
or account method exists on either adapter.

Longbridge (option_quote: no bid / ask, no Greeks) and IBKR (needs the user's own Gateway login)
are not used here; ORATS needs a paid key. See the design doc for the field table.

Adapters are loaded by "module:Class" strings (architecture rule: services import no provider)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pqp.core.config import Settings
from pqp.market_data.edge_live import DEFAULT_RATE, YAHOO, daily_closes, load, yahoo_chains
from pqp.market_data.options.normalize import from_cboe, from_yahoo

CBOE = "pqp.market_data.providers.cboe:CboeProvider"


def cboe_symbol(symbol: str) -> str:
    return "_" + symbol[1:] if symbol.startswith("^") else symbol


async def otm_chain(symbol: str, settings: Settings | None = None,
                    now: datetime | None = None) -> dict[str, Any]:  # fmt: skip
    """{"snapshot", "prev_close", "spot_at", "provider", "errors"}; raises when no source
    answers (the service reports DATA_SOURCE_UNAVAILABLE with the errors)."""
    settings = settings or Settings()
    now = now or datetime.now(UTC)
    errors: dict[str, str] = {}
    sym = symbol.upper()
    try:
        chain = await load(CBOE)(settings).get_full_chain(cboe_symbol(sym))
        snap = from_cboe(chain, now=now)
        prev = {str(q.contract): float(q.prev_close) for q in chain.contracts
                if q.prev_close is not None}  # fmt: skip
        return {"snapshot": snap, "prev_close": prev, "spot_at": chain.underlying_at,
                "provider": "cboe", "errors": errors}  # fmt: skip
    except Exception as exc:
        errors["cboe"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    try:
        yahoo = load(YAHOO)(settings)
        closes = await daily_closes(yahoo, sym.replace(".", "-"), now, days=10)
        chains, spot, spot_src = await yahoo_chains(yahoo, sym, closes, now, errors)
        snap = from_yahoo(chains, spot=spot, spot_source=spot_src, now=now, r=DEFAULT_RATE)
        return {"snapshot": snap, "prev_close": {}, "spot_at": None, "provider": "yahoo_market",
                "errors": errors}  # fmt: skip
    except Exception as exc:
        errors["yahoo_market"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    raise LookupError("; ".join(f"{k}: {v}" for k, v in errors.items()))


__all__ = ["CBOE", "cboe_symbol", "otm_chain"]
