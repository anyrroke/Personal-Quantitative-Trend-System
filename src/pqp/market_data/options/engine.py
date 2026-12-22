"""Options intelligence runtime engine (2026-12-19): collects real option chains for the
registry universe, computes the pqp.options_intel metrics / sentiment / aggregates, and runs the
market-level point-in-time calibration on official FRED history.

Sources (all injected, duck-typed; none imported here):
  chains        Yahoo option chains (unofficial, LIVE), ORATS / Longbridge when configured;
  spot          the hub's own latest stock quote (never a vendor's option reference price);
  closes        the hub's daily bars (realised volatility);
  profiles      FMP profile (sector / industry) and quote (market cap) when configured;
  earnings      FMP earnings calendar when configured;
  rates         FRED DTB3 (3-month T-bill) when configured, else an explicit assumption;
  calibration   FRED SP500 / VIXCLS / VXVCLS when configured.
Nothing is persisted (in-memory, NOT_PERSISTED); IV history accumulates only while running,
except SPX / SPY where the VIX history (FRED) is used as a labelled IV30 proxy."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pqp.market_data.options.normalize import from_orats_strikes, from_yahoo
from pqp.market_data.providers.base import MacroRequest
from pqp.options_intel import aggregate as agg
from pqp.options_intel import calibration as cal
from pqp.options_intel import sentiment
from pqp.options_intel.contracts import FIELD_MAP

log = logging.getLogger(__name__)
TARGET_DAYS = (7, 14, 30, 45, 60, 90, 120)
DEFAULT_RATE = 0.04


@dataclass
class UniverseEntry:
    symbol: str  # canonical (registry)
    vendor_symbol: str  # option chain symbol at the chain provider
    instrument_id: int
    asset_type: str
    tracks: str | None = None


@dataclass
class EngineSources:
    chains: Any = None  # get_option_chain(symbol, expiry) -> OptionChain (Yahoo-shaped)
    spot: Callable[[str], tuple[float | None, str]] = lambda s: (None, "-")
    closes: Callable[[str], Sequence[float]] = lambda s: ()
    fmp: Any = None  # profile(), quote(), earnings_calendar()
    fred: Any = None  # fetch_macro(MacroRequest)
    orats: Any = None  # strikes(tickers) -> documented ORATS rows (primary when configured)
    statuses: dict[str, dict[str, str]] = field(default_factory=dict)  # provider health view


def _num(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def pick_expiries(available: Sequence[str], now: datetime, max_days: int = 150) -> list[str]:
    exps = [(e, (date.fromisoformat(e) - now.date()).days) for e in available]
    exps = [(e, d) for e, d in exps if 1 <= d <= max_days]
    chosen: list[str] = []
    for target in TARGET_DAYS:
        if exps:
            e = min(exps, key=lambda x: abs(x[1] - target))[0]
            if e not in chosen:
                chosen.append(e)
    return sorted(chosen)


class OptionsIntelEngine:
    def __init__(self, universe: Sequence[UniverseEntry], sources: EngineSources,
                 clock: Callable[[], datetime] | None = None) -> None:  # fmt: skip
        self.universe = list(universe)
        self.src = sources
        self.clock = clock or (lambda: datetime.now(UTC))
        self.reports: dict[str, dict[str, Any]] = {}
        self.groups: dict[str, Any] = {}
        self.answers: dict[str, Any] = {}
        self.calibration: dict[str, Any] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.earnings: dict[str, date] = {}
        self.rate: tuple[float, str] = (DEFAULT_RATE, "ASSUMED_RISK_FREE_4PCT")
        self.iv_history: dict[str, list[tuple[date, float]]] = {}
        self.vix_history: list[tuple[date, float]] = []
        self.errors: dict[str, str] = {}
        self.history: list[dict[str, Any]] = []  # per-run market summary (in memory)
        self.last_run: datetime | None = None

    # ---- reference data ---------------------------------------------------------------------

    async def refresh_reference(self) -> None:
        """Sector / industry / market cap (FMP), earnings dates (FMP), risk-free rate (FRED)."""
        now = self.clock()
        if self.src.fmp is not None:
            for u in self.universe:
                if u.asset_type == "INDEX":
                    continue
                try:  # the profile carries sector, industry AND marketCap: one request
                    prof = await self.src.fmp.profile(u.symbol.replace(".", "-"))
                except Exception as exc:  # recorded per symbol (e.g. 429 daily quota)
                    self.errors[f"fmp:profile:{u.symbol}"] = (
                        f"{type(exc).__name__}: {str(exc)[:120]}"
                    )
                    continue
                self.profiles[u.symbol] = {
                    "sector": getattr(prof, "sector", None), "industry": getattr(prof, "industry",
                                                                                  None),
                    "is_etf": getattr(prof, "is_etf", None),
                    "market_cap": _num(getattr(prof, "market_cap", None)),
                    "source": "fmp profile",
                    "received_at": now.isoformat()}  # fmt: skip
            try:
                rows = await self.src.fmp.earnings_calendar(
                    now.date(), now.date() + timedelta(days=120)
                )
                wanted = {u.symbol.replace(".", "-"): u.symbol for u in self.universe}
                for r in rows:
                    sym = wanted.get(str(r.get("symbol")))
                    d = r.get("date")
                    if sym and d:
                        e = date.fromisoformat(str(d)[:10])
                        if e >= now.date() and (sym not in self.earnings or e < self.earnings[sym]):
                            self.earnings[sym] = e
            except Exception as exc:
                self.errors["fmp:earnings"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        if self.src.fred is not None:
            obs = await self._fred("DTB3", 30)
            last = next((v for _, v in reversed(obs) if v is not None), None)
            if last is not None:
                self.rate = (last / 100.0, f"FRED DTB3 {obs[-1][0].isoformat()}")

    async def _fred(self, series: str, days: int) -> list[tuple[date, float | None]]:
        end = self.clock().date()
        try:
            res = await self.src.fred.fetch_macro(
                MacroRequest(source_series_id=series, start=end - timedelta(days=days), end=end)
            )
        except Exception as exc:
            self.errors[f"fred:{series}"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            return []
        rows = sorted(
            (
                (r.observation_date, None if r.value is None else float(r.value))
                for b in res.batches
                for r in b.records
            ),
            key=lambda x: x[0],
        )
        return rows

    # ---- chains + analysis ------------------------------------------------------------------

    async def refresh(self) -> None:
        now = self.clock()
        r, r_note = self.rate
        units = []
        for u in self.universe:
            spot, spot_src = self.src.spot(u.symbol)
            snap = None
            no_options = False
            if self.src.orats is not None:  # primary per the provider priority, when configured
                try:
                    rows = await self.src.orats.strikes([u.vendor_symbol.lstrip("^")])
                    if rows:
                        snap = from_orats_strikes(
                            rows, spot=spot, spot_source=spot_src, now=now, r=r
                        )
                    self.errors.pop(f"orats:{u.symbol}", None)
                except Exception as exc:  # falls back to the next chain source, recorded
                    self.errors[f"orats:{u.symbol}"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            if snap is None and self.src.chains is not None:
                try:
                    first = await self.src.chains.get_option_chain(u.vendor_symbol)
                    exps = pick_expiries(first.expirations_available, now)
                    chains = [first] + [
                        await self.src.chains.get_option_chain(u.vendor_symbol, e)
                        for e in exps
                        if e != first.expiry.isoformat()
                    ]
                    if any(ch.contracts for ch in chains):
                        snap = from_yahoo(chains, spot=spot, spot_source=spot_src, now=now, r=r)
                    self.errors.pop(f"chain:{u.symbol}", None)
                except Exception as exc:  # one underlying failing never stops the rest
                    if "no option expirations" in str(exc):
                        no_options = True  # not an error: nothing listed at this provider
                    else:
                        self.errors[f"chain:{u.symbol}"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            hist = self._iv_history(u)
            rep = sentiment.analyse(
                snap,
                underlying=u.symbol,
                instrument_id=u.instrument_id,
                asset_type=u.asset_type,
                now=now,
                r=r,
                closes=self.src.closes(u.symbol),
                earnings=self.earnings.get(u.symbol),
                iv_history=hist,
                r_note="" if r_note.startswith("FRED") else r_note,
            )
            if snap is not None and spot is None:
                rep.flags.append("NO_UNDERLYING_QUOTE")
            if no_options:
                rep.flags.append("NO_OPTIONS_LISTED_AT_PROVIDER")
            iv30 = rep.metrics.get("iv30")
            if iv30 is not None and iv30.value is not None:
                h = self.iv_history.setdefault(u.symbol, [])
                if not h or h[-1][0] != now.date():
                    h.append((now.date(), iv30.value))
            d = rep.as_dict()
            d["iv_history_basis"] = (
                "FRED VIXCLS / 100 as SPX IV30 proxy (VIX_AS_SPX_IV30_PROXY)"
                if u.symbol in ("SPX", "SPY") and self.vix_history
                else f"in-memory daily IV30 snapshots ({len(hist)})"
            )
            prof = self.profiles.get(u.symbol, {})
            d["classification"] = {k: prof.get(k) for k in ("sector", "industry", "source")}
            self.reports[u.symbol] = d
            units.append(agg.Unit(u.symbol, u.instrument_id, u.asset_type, d, prof.get("sector"),
                                  prof.get("industry"), prof.get("source"), u.tracks,
                                  prof.get("market_cap")))  # fmt: skip
        gs = agg.groups(units)
        self.groups = {k: g.as_dict() for k, g in gs.items()}
        self.answers = agg.answers(units, gs)
        self.answers["q8_forward_distribution"] = self.calibration.get("q8") or {
            "answer": "INSUFFICIENT_DATA",
            "reason": "market calibration not run (needs FRED)",
        }
        self.last_run = now
        us = self.groups.get("us_equity", {}).get("components", {})
        self.history.append(
            {
                "as_of": now.isoformat(),
                **{c: (us.get(c, {}).get("equal") or {}).get("value") for c in agg.COMPONENT_NAMES},
            }
        )
        del self.history[:-500]

    def _iv_history(self, u: UniverseEntry) -> list[float]:
        if u.symbol in ("SPX", "SPY") and self.vix_history:
            return [v / 100.0 for _, v in self.vix_history]
        return [v for _, v in self.iv_history.get(u.symbol, [])]

    # ---- market-level calibration (FRED) ------------------------------------------------------

    async def refresh_calibration(self, years: int = 20) -> None:
        if self.src.fred is None:
            self.calibration = {
                "status": "BLOCKED_CREDENTIALS",
                "reason": "FRED not configured (FRED_API_KEY)",
            }
            return
        days = years * 366
        spx = {d: v for d, v in await self._fred("SP500", days) if v is not None}
        vix = {d: v for d, v in await self._fred("VIXCLS", days) if v is not None}
        vix3m = {d: v for d, v in await self._fred("VXVCLS", days) if v is not None}
        self.vix_history = sorted(vix.items())
        dates, (px, vx) = cal.align(spx, vix)
        if len(dates) < 1000:
            self.calibration = {"status": "INSUFFICIENT_HISTORY", "observations": len(dates)}
            return
        rv = cal.rolling_rv(px, 20)
        ratio = [
            None if r is None or r <= 0 else v / 100.0 / r for v, r in zip(vx, rv, strict=True)
        ]
        term = [None if d not in vix3m or not vix3m[d] else vix[d] / vix3m[d] for d in dates]
        out: dict[str, Any] = {"status": "OK", "source": "FRED SP500, VIXCLS, VXVCLS (official)",
                               "observations": len(dates), "first": dates[0].isoformat(),
                               "last": dates[-1].isoformat(), "point_in_time": True,
                               "features": {"vix_rv20_ratio": "VIX/100 / RV20(SP500)",
                                            "vix_term_ratio": "VIX / VIX3M (> 1 = inverted)",
                                            "vix_level": "VIX close"}}  # fmt: skip
        tests = []
        for fname, feat in (
            ("vix_rv20_ratio", ratio),
            ("vix_term_ratio", term),
            ("vix_level", list(vx)),
        ):
            for h, thr in ((5, -0.03), (20, -0.05)):
                fr = cal.forward_returns(px, h)
                ev = [None if x is None else x < thr for x in fr]
                tests.append(
                    cal.walk_forward(
                        feat, ev, h, event=f"SP500 {h}d return < {thr:.0%}", feature_name=fname
                    ).as_dict()
                )
        out["walk_forward"] = tests
        out["state_distributions"] = {
            n: cal.state_distribution(f, px)
            for n, f in (("vix_rv20_ratio", ratio), ("vix_term_ratio", term))
        }
        self.calibration = out
        cur = out["state_distributions"]["vix_rv20_ratio"]
        self.calibration["q8"] = {
            "answer": {h: cur.get(h) for h in ("1d", "5d", "10d", "20d")}
            if isinstance(cur, dict)
            else cur,
            "conditioning": "current VIX/RV20 quintile (FRED history)",
            "flags": ["DESCRIPTIVE_IN_SAMPLE_DISTRIBUTION", "SEE_WALK_FORWARD_FOR_SKILL"],
        }

    # ---- views ---------------------------------------------------------------------------------

    def overview(self) -> dict[str, Any]:
        return {
            "as_of": self.last_run.isoformat() if self.last_run else None,
            "risk_free_rate": {"value": self.rate[0], "basis": self.rate[1]},
            "groups": self.groups,
            "answers": self.answers,
            "coverage": {s: r.get("status") for s, r in self.reports.items()},
            "providers": self.src.statuses,
            "errors": dict(self.errors),
            "rule_version": sentiment.RULE_VERSION,
            "persistence": "NOT_PERSISTED",
        }

    def underlying(self, symbol: str) -> dict[str, Any] | None:
        return self.reports.get(symbol)

    def field_map(self) -> Mapping[str, Any]:
        return {
            p: {k: v.__dict__ | {"basis": v.basis.value} for k, v in m.items()}
            for p, m in FIELD_MAP.items()
        }
