"""ORATS Data API adapter (read-only; 2026-12-19).

Endpoints, parameters and field names are taken from the official documentation read on
2026-12-19 (docs/audits/phase-options-intelligence/evidence/official-api-docs-check.md):
base https://api.orats.io/datav2, token as the `token` query parameter (never an Authorization
header; redacted from raw envelopes and logs). Delayed: /strikes, /summaries, /cores, /ivrank;
live: /live/strikes, /live/expirations; historical: /hist/strikes, /hist/ivrank; time & sales:
/live/time-sales/option (no Greeks / IV / stockPrice in rows), /hist/time-sales/option (1-minute
Greeks snapshot, iv, delta, gamma; no theta / vega). `aggressorSide` is BUY / SELL / blank -
blank stays unknown. Subscription coverage is NOT assumed: `verify()` probes each endpoint.
Without ORATS_TOKEN nothing is sent."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any

import httpx

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.errors import (
    AuthenticationError,
    DataFormatError,
    PermissionDeniedError,
    ProviderError,
    RateLimitedError,
    SymbolNotFoundError,
)

CODE = "orats"
BASE = "https://api.orats.io/datav2"
MAX_TICKERS = 10  # documented cap for multi-ticker parameters
# endpoint -> (path, sample params) for verify(); probes use one liquid ticker
PROBES: Mapping[str, tuple[str, dict[str, Any]]] = {
    "strikes_delayed": ("strikes", {"ticker": "SPY", "dte": "25,35"}),
    "summaries_delayed": ("summaries", {"ticker": "SPY"}),
    "cores_delayed": ("cores", {"ticker": "SPY", "fields": "ticker,tradeDate,iv30d"}),
    "ivrank_delayed": ("ivrank", {"ticker": "SPY"}),
    "live_expirations": ("live/expirations", {"ticker": "SPY"}),
    "hist_strikes": ("hist/strikes", {"ticker": "SPY", "tradeDate": "2026-12-01"}),
    "hist_ivrank": ("hist/ivrank", {"ticker": "SPY", "tradeDate": "2026-12-01"}),
    "live_time_sales_option": ("live/time-sales/option", {"ticker": "SPY"}),
    "hist_time_sales_option": (
        "hist/time-sales/option",
        {"ticker": "SPY", "tradeDate": "2026-12-01", "minSize": "500"},
    ),
}


def _rows(payload: Any, endpoint: str) -> list[dict[str, Any]]:
    """ORATS answers a JSON object with a `data` list (or a bare list); anything else is a
    format error - never guessed."""
    data = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(data, list):
        raise DataFormatError(CODE, f"{endpoint}: no data list in the response")
    return [r for r in data if isinstance(r, dict)]


def _f(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and x not in (float("inf"), float("-inf")) else None


def _d(v: Any) -> date | None:
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _ts(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(UTC) if t.tzinfo else None  # zone-less: never guessed


class OratsProvider:
    code = CODE

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.settings = settings
        self._clock = clock or (lambda: datetime.now(UTC))
        self._http = JsonHttpClient(CODE, transport=transport, secret_params=("token",))

    def now(self) -> datetime:
        return self._clock()

    def _token(self) -> str:
        t = self.settings.orats_token
        if t is None or not t.get_secret_value():
            raise MissingCredentialsError("ORATS", ["ORATS_TOKEN"])
        return t.get_secret_value()

    async def _get(self, path: str, params: Mapping[str, Any]) -> list[dict[str, Any]]:
        token = self._token()  # before any request
        payload, _ = await self._http.get_json(f"{BASE}/{path}", path, {**params, "token": token})
        return _rows(payload, path)

    # ---- documented endpoints --------------------------------------------------------------

    async def strikes(
        self,
        tickers: Sequence[str],
        *,
        live: bool = False,
        dte: str | None = None,
        delta: str | None = None,
    ) -> list[dict[str, Any]]:
        if not tickers or len(tickers) > MAX_TICKERS:
            raise ValueError(f"1..{MAX_TICKERS} tickers per request")
        if live:  # live/strikes documents `ticker` only
            return await self._get("live/strikes", {"ticker": ",".join(tickers)})
        params: dict[str, Any] = {"ticker": ",".join(tickers)}
        if dte:
            params["dte"] = dte
        if delta:
            params["delta"] = delta
        return await self._get("strikes", params)

    async def hist_strikes(self, ticker: str, trade_date: date) -> list[dict[str, Any]]:
        return await self._get(
            "hist/strikes", {"ticker": ticker, "tradeDate": trade_date.isoformat()}
        )

    async def expirations(self, ticker: str) -> list[date]:
        """live/expirations. The response field layout is not stated in the docs read on
        2026-12-19: date strings or objects with `expirDate` are accepted; anything else is a
        DataFormatError (no guessing)."""
        token = self._token()
        payload, _ = await self._http.get_json(
            f"{BASE}/live/expirations", "live/expirations", {"ticker": ticker, "token": token}
        )
        data = payload.get("data") if isinstance(payload, dict) else payload
        if not isinstance(data, list):
            raise DataFormatError(CODE, "live/expirations: no data list in the response")
        out = set()
        for item in data:
            d = (
                _d(item)
                if isinstance(item, str)
                else (_d(item.get("expirDate")) if isinstance(item, dict) else None)
            )
            if d is None:
                raise DataFormatError(CODE, "live/expirations: unrecognised item layout")
            out.add(d)
        return sorted(out)

    async def summaries(self, ticker: str) -> list[dict[str, Any]]:
        return await self._get("summaries", {"ticker": ticker})

    async def cores(self, ticker: str, fields: Sequence[str] = ()) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"ticker": ticker}
        if fields:
            params["fields"] = ",".join(fields)
        return await self._get("cores", params)

    async def ivrank(self, ticker: str, trade_date: date | None = None) -> list[dict[str, Any]]:
        if trade_date is None:
            return await self._get("ivrank", {"ticker": ticker})
        return await self._get(
            "hist/ivrank", {"ticker": ticker, "tradeDate": trade_date.isoformat()}
        )

    async def time_sales(
        self,
        ticker: str,
        *,
        trade_date: date | None = None,
        live: bool = True,
        min_size: int | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"ticker": ticker}
        if trade_date is not None:
            params["tradeDate"] = trade_date.isoformat()
        elif not live:
            raise ValueError("hist/time-sales/option requires tradeDate")
        if min_size:
            params["minSize"] = str(min_size)
        path = "live/time-sales/option" if live else "hist/time-sales/option"
        try:
            return await self._get(path, params)
        except SymbolNotFoundError:  # documented: 404 when there is no tape for the date
            return []

    async def verify(self) -> dict[str, str]:
        """Per endpoint: what THIS token may call (subscription not assumed)."""
        if self.settings.orats_token is None or not self.settings.orats_token.get_secret_value():
            return {name: "BLOCKED_CREDENTIALS" for name in PROBES}
        out: dict[str, str] = {}
        for name, (path, params) in PROBES.items():
            try:
                rows = await self._get(path, params)
                out[name] = "LIVE_DATA_VERIFIED" if rows else "AUTHENTICATED_NO_ROWS"
            except AuthenticationError:
                out[name] = "BLOCKED_CREDENTIALS"
            except PermissionDeniedError:
                out[name] = "BLOCKED_PERMISSION"
            except SymbolNotFoundError:
                out[name] = "AUTHENTICATED_NO_DATA"
            except RateLimitedError:
                out[name] = "RATE_LIMITED"
            except ProviderError as exc:
                out[name] = f"ERROR:{type(exc).__name__}"
        return out


__all__ = ["BASE", "CODE", "MAX_TICKERS", "PROBES", "OratsProvider"]
