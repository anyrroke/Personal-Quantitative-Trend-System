"""Live real-provider data for the Dashboard (Phase 3C-R2 / 3E, 2026-12-12) on the Phase 9
service layer. The service only reads plain JSON views from a `LiveDataSource`
(pqp.market_data.live.LiveDataHub, wired by the composition root for EXPLICITLY configured,
authorised providers). Rules:

* no source configured -> INSUFFICIENT_DATA + NO_DATA_SOURCE_CONFIGURED (never invented data);
* source configured but nothing collected yet -> INSUFFICIENT_DATA + NO_DATA_YET;
* real data is labelled REAL_PROVIDER_DATA, the in-memory store NOT_PERSISTED, and every
  result is UNVERIFIED (independent review of the live integrations is pending) - so at best
  PARTIAL, never plain OK;
* each record carries its own source / event time / receipt time / quality fields.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

from pqp.services.result import NO_DATA_SOURCE_CONFIGURED, ContractStatus, ServiceResult, Trust
from pqp.services.shapes import JSON

LIVE_FLAGS = ("REAL_PROVIDER_DATA", "NOT_PERSISTED")


class LiveDataSource(Protocol):
    configured: bool

    def sources(self) -> dict[str, Any]: ...
    def quotes(self) -> list[dict[str, Any]]: ...
    def bars(self, symbol: str) -> dict[str, Any] | None: ...
    def news_items(self, symbol: str | None = None, category: str | None = None,
                   limit: int = 50) -> list[dict[str, Any]]: ...  # fmt: skip
    def options(self, symbol: str) -> dict[str, Any] | None: ...
    def prediction_markets(self, limit: int = 100) -> dict[str, Any]: ...
    @property
    def news_mode(self) -> str: ...
    def macro(self) -> dict[str, Any]: ...
    def data_quality(self) -> dict[str, Any]: ...
    def has_source(self, kind: str) -> bool: ...
    def curated_quotes(self) -> dict[str, Any]: ...
    def options_intel(self, symbol: str | None = None) -> dict[str, Any] | None: ...
    def options_calibration(self) -> dict[str, Any] | None: ...
    def filings(self, symbol: str | None = None) -> dict[str, Any]: ...
    def financials(self, symbol: str) -> dict[str, Any] | None: ...
    def official_data(self) -> dict[str, Any] | None: ...
    def data_health(self, window_days: int = 30) -> dict[str, Any]: ...
    def prenews_view(self) -> dict[str, Any] | None: ...


class LiveDataService:
    def __init__(self, source: LiveDataSource | None, clock: Callable[[], datetime]) -> None:
        self._s, self._clock = source, clock

    def _unconfigured(self, value: Any) -> ServiceResult[Any]:
        return ServiceResult(ContractStatus.INSUFFICIENT_DATA, value, as_of=self._clock(),
                             flags=(NO_DATA_SOURCE_CONFIGURED,))  # fmt: skip

    def _result(self, value: Any, present: bool, sources: tuple[str, ...] = (),
                extra: tuple[str, ...] = ()) -> ServiceResult[Any]:  # fmt: skip
        if not present:
            return ServiceResult(ContractStatus.INSUFFICIENT_DATA, value, trust=Trust.UNVERIFIED,
                                 as_of=self._clock(), sources=sources,
                                 flags=(*LIVE_FLAGS, "NO_DATA_YET", *extra))  # fmt: skip
        return ServiceResult(ContractStatus.PARTIAL, value, trust=Trust.UNVERIFIED,
                             as_of=self._clock(), sources=sources,
                             flags=(*LIVE_FLAGS, *extra))  # fmt: skip

    def data_sources(self) -> ServiceResult[JSON]:
        if self._s is None or not self._s.configured:
            return self._unconfigured({"sources": {}, "note": "no real data source is configured "
                                       "(PQP_DATA_SOURCES); nothing is collected"})  # fmt: skip
        v = self._s.sources()
        return self._result(v, bool(v.get("sources")))

    def quotes(self) -> ServiceResult[list[JSON]]:
        if self._s is None or not self._s.configured:
            return self._unconfigured([])
        rows = self._s.quotes()
        extra: tuple[str, ...] = ()
        if any(r["timestamp_basis"] == "RECEIVED" for r in rows):
            extra += ("EVENT_TIME_UNKNOWN",)
        if any(r["feed"] == "UNKNOWN" for r in rows):
            extra += ("FEED_TYPE_UNKNOWN",)
        return self._result(rows, bool(rows), tuple(sorted({r["source"] for r in rows})), extra)

    def bars(self, symbol: str) -> ServiceResult[JSON]:
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.bars(symbol)
        return self._result(v, bool(v and v["bars"]), (v["source"],) if v else ())

    def news(
        self, symbol: str | None, category: str | None, limit: int
    ) -> ServiceResult[list[JSON]]:
        if self._s is None or not self._s.configured:
            return self._unconfigured([])
        rows = self._s.news_items(symbol, category, limit)
        mode = self._s.news_mode
        if mode == "NO_DATA_SOURCE_CONFIGURED":
            return self._unconfigured(rows)
        return self._result(rows, bool(rows), tuple(sorted({r["provider"] for r in rows})),
                            (mode,))  # fmt: skip

    def options(self, symbol: str) -> ServiceResult[JSON]:
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.options(symbol)
        return self._result(v, bool(v and v["contracts"]), (v["source"],) if v else ())

    def prediction_markets(self, limit: int) -> ServiceResult[JSON]:
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.prediction_markets(limit)
        return self._result(v, bool(v["markets"]), ("kalshi",),
                            ("PRICE_IMPLIED_NOT_FORECAST",))  # fmt: skip

    def _research(self, kind: str) -> bool:
        return self._s is not None and self._s.configured and self._s.has_source(kind)

    def prenews(self) -> ServiceResult[JSON]:
        """MI-5B: pre-news anomaly monitor (alert levels, signals, Kalshi, limitations)."""
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.prenews_view()
        if v is None:
            return self._unconfigured(None)
        return self._result(v, bool(v.get("clusters")), ("kalshi", "yahoo_market"),
                            ("ANOMALY_NOT_NEWS", "MODEL_UNVALIDATED"))  # fmt: skip

    def data_health(self) -> ServiceResult[JSON]:
        """R10-4: missing-bar ratios, freshness, provider status / errors, primary-backup."""
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.data_health()
        return self._result(v, bool(v["series"]), (), ("CALENDAR_EXPECTED_BARS_REGULAR_SESSION",))

    def official_data(self) -> ServiceResult[JSON]:
        """R9: free official data sets (Treasury, CFTC, World Bank, ECB, BLS, GDELT...)."""
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.official_data()
        if v is None:
            return self._unconfigured(None)
        live = sorted(k for k, st in v["providers"].items() if st["status"] == "LIVE_VERIFIED")
        return self._result(v, bool(live), tuple(live), ("OFFICIAL_RELEASE_TIMES_NOT_IN_DATA",))

    def macro(self) -> ServiceResult[JSON]:
        if self._s is None or not self._research("macro"):
            return self._unconfigured(None)
        v = self._s.macro()
        sources = tuple(sorted({x["source"] for x in v["series"] if x["source"]}))
        return self._result(v, bool(v["collected"]), sources, ("LATEST_VINTAGE_ONLY",))

    def filings(self, symbol: str | None) -> ServiceResult[JSON]:
        if self._s is None or not self._research("filings"):
            return self._unconfigured(None)
        v = self._s.filings(symbol)
        return self._result(v, bool(v["filings"]), (v["source"],), ("CIK_FROM_SEED_FILE",))

    def financials(self, symbol: str) -> ServiceResult[JSON]:
        if self._s is None or not self._research("financials"):
            return self._unconfigured(None)
        v = self._s.financials(symbol)
        return self._result(v, bool(v and any(v["statements"].values())),
                            (v["source"],) if v and v["source"] else (),
                            ("AS_REPORTED_BY_VENDOR",))  # fmt: skip

    def data_quality(self) -> ServiceResult[JSON]:
        if self._s is None or not self._s.configured:
            return self._unconfigured(None)
        v = self._s.data_quality()
        present = bool(v["quotes"]["total"] or v["bars"]["series"] or v["news"]["stories"])
        return self._result(v, present, (), ("THIS_PROCESS_ONLY",))

    def curated_quotes(self) -> ServiceResult[JSON]:
        if self._s is None or not self._s.configured or not self._s.quotes():
            return (self._unconfigured(None) if self._s is None or not self._s.configured
                    else self._result(None, False))  # fmt: skip
        v = self._s.curated_quotes()
        selected = [q for q in v["quotes"] if q["status"] == "CURATED"]
        extra: tuple[str, ...] = ("CURATED_SELECTION",)
        if len(v["providers"]) < 2:
            extra += ("SINGLE_QUOTE_PROVIDER",)  # nothing to choose between
        if any(q["findings"] for q in v["quotes"]):
            extra += ("PRICE_DIVERGENCE",)
        if len(selected) < len(v["quotes"]):
            extra += ("SOME_INSTRUMENTS_WITHOUT_ELIGIBLE_SOURCE",)
        return self._result(v, bool(selected), tuple(v["providers"]), extra)

    def options_overview(self) -> ServiceResult[JSON]:
        """Market-wide options sentiment: groups, answers, coverage, provider health."""
        if self._s is None or not self._research("options_intel"):
            return self._unconfigured(None)
        v = self._s.options_intel()
        present = bool(v and v.get("as_of"))
        return self._result(v, present, ("options_intel",),
                            ("UNCALIBRATED", "RULE_BASED", "MODEL_COMPUTED_GREEKS"))  # fmt: skip

    def options_underlying(self, symbol: str) -> ServiceResult[JSON]:
        if self._s is None or not self._research("options_intel"):
            return self._unconfigured(None)
        v = self._s.options_intel(symbol)
        return self._result(
            v,
            bool(v and v.get("status") != "NOT_AVAILABLE"),
            (str(v.get("provider")),) if v else (),
            ("UNCALIBRATED",),
        )

    def options_calibration(self) -> ServiceResult[JSON]:
        if self._s is None or not self._research("options_intel"):
            return self._unconfigured(None)
        v = self._s.options_calibration()
        return self._result(
            v,
            bool(v and v.get("status") == "OK"),
            ("fred",),
            ("POINT_IN_TIME", "OUT_OF_SAMPLE_WALK_FORWARD"),
        )
