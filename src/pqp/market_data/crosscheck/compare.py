"""Compare normalised observations across sources.

Daily bars, per (symbol, session):
* consensus = median of the sources' values, per field (open / high / low / close);
* a source is an outlier when any price field is more than `price_tol_bps` from consensus;
* AGREE when at least two sources report and none is an outlier, DISAGREE otherwise,
  SINGLE_SOURCE when only one source has the day;
* `missing` lists sources that returned bars for the symbol but not for this day;
* volume is compared among consolidated feeds only (IEX-only volume is a fraction by design);
* when the outliers' adjustment basis differs from the others (raw vs split), the note says so:
  that is the usual cause right after a split, not a bad price.
Quotes: the same median rule with a wider tolerance, plus the age gap between quotes (delayed
feeds lag), because quotes are not taken at one instant."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from statistics import median

from pqp.market_data.crosscheck.sources import DailyObs, QuoteObs

PRICE_FIELDS = ("open", "high", "low", "close")


class Verdict(StrEnum):
    AGREE = "AGREE"
    DISAGREE = "DISAGREE"
    SINGLE_SOURCE = "SINGLE_SOURCE"


@dataclass(frozen=True)
class DayCheck:
    symbol: str
    session_date: date
    verdict: Verdict
    consensus_close: Decimal | None
    closes: dict[str, Decimal | None]
    max_dev_bps: dict[str, float]  # per source: worst price-field deviation from consensus
    outliers: tuple[str, ...]
    missing: tuple[str, ...]
    volume_outliers: tuple[str, ...]
    note: str = ""


@dataclass(frozen=True)
class QuoteCheck:
    symbol: str
    verdict: Verdict
    consensus: Decimal | None
    prices: dict[str, Decimal | None]
    dev_bps: dict[str, float]
    outliers: tuple[str, ...]
    max_age_gap_s: float | None


def _bps(value: Decimal, ref: Decimal) -> float:
    return float(abs(value - ref) / ref * 10000) if ref else 0.0


def _median(values: Iterable[Decimal | None]) -> Decimal | None:
    vals = [v for v in values if v is not None]
    return Decimal(str(median(vals))) if vals else None


def compare_daily(obs: Sequence[DailyObs], *, price_tol_bps: float = 50.0,
                  volume_tol: float = 0.10) -> list[DayCheck]:  # fmt: skip
    by_day: dict[tuple[str, date], dict[str, DailyObs]] = defaultdict(dict)
    sources_by_symbol: dict[str, set[str]] = defaultdict(set)
    for o in obs:
        by_day[(o.symbol, o.session_date)][o.source] = o
        sources_by_symbol[o.symbol].add(o.source)

    out = []
    for (symbol, day), rows in sorted(by_day.items()):
        consensus = {f: _median(getattr(r, f) for r in rows.values()) for f in PRICE_FIELDS}
        devs: dict[str, float] = {}
        for src, r in rows.items():
            worst = 0.0
            for f in PRICE_FIELDS:
                v, ref = getattr(r, f), consensus[f]
                if v is not None and ref is not None:
                    worst = max(worst, _bps(v, ref))
            devs[src] = round(worst, 1)
        outliers = tuple(sorted(s for s, d in devs.items() if d > price_tol_bps))
        if len(rows) < 2:
            verdict = Verdict.SINGLE_SOURCE
        else:
            verdict = Verdict.DISAGREE if outliers else Verdict.AGREE

        cons_vol = {s: r.volume for s, r in rows.items()
                    if r.volume_basis == "consolidated" and r.volume is not None}  # fmt: skip
        vol_out: tuple[str, ...] = ()
        if len(cons_vol) >= 2:
            ref_v = _median(cons_vol.values())
            if ref_v:
                vol_out = tuple(
                    sorted(
                        s
                        for s, v in cons_vol.items()
                        if abs(v - ref_v) / ref_v > Decimal(str(volume_tol))
                    )
                )

        note = ""
        if outliers:
            out_basis = {rows[s].adjustment for s in outliers}
            rest_basis = {r.adjustment for s, r in rows.items() if s not in outliers}
            if rest_basis and not out_basis & rest_basis:
                note = (f"adjustment basis differs ({'/'.join(sorted(out_basis))} vs "
                        f"{'/'.join(sorted(rest_basis))}): check for a split")  # fmt: skip
        out.append(DayCheck(
            symbol, day, verdict, consensus["close"], {s: r.close for s, r in rows.items()},
            devs, outliers, tuple(sorted(sources_by_symbol[symbol] - rows.keys())), vol_out, note,
        ))  # fmt: skip
    return out


def compare_quotes(quotes: Sequence[QuoteObs], *, price_tol_bps: float = 100.0
                   ) -> list[QuoteCheck]:  # fmt: skip
    by_symbol: dict[str, list[QuoteObs]] = defaultdict(list)
    for q in quotes:
        by_symbol[q.symbol].append(q)
    out = []
    for symbol, qs in sorted(by_symbol.items()):
        ref = _median(q.price for q in qs)
        devs = {q.source: round(_bps(q.price, ref), 1) for q in qs
                if q.price is not None and ref is not None}  # fmt: skip
        outliers = tuple(sorted(s for s, d in devs.items() if d > price_tol_bps))
        times = [q.as_of for q in qs if isinstance(q.as_of, datetime)]
        gap = (max(times) - min(times)).total_seconds() if len(times) >= 2 else None
        if len(devs) < 2:
            verdict = Verdict.SINGLE_SOURCE
        else:
            verdict = Verdict.DISAGREE if outliers else Verdict.AGREE
        out.append(QuoteCheck(symbol, verdict, ref, {q.source: q.price for q in qs}, devs,
                              outliers, gap))  # fmt: skip
    return out
