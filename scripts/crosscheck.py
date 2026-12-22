"""Cross-check daily bars and quotes for a few symbols across the free price providers.

    uv run python scripts/crosscheck.py AAPL MSFT --days 10
    uv run python scripts/crosscheck.py SPY --quotes --sources finnhub alpaca twelvedata
    uv run python scripts/crosscheck.py AAPL --json out.json

Keys come from .env; a source without a key shows NO_KEY and sends nothing. Keep the symbol list
short: Alpha Vantage allows 25 calls / day and Twelve Data 8 / minute on the free plans."""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pqp.core.config import Settings
from pqp.market_data.crosscheck import (
    SOURCES,
    compare_daily,
    compare_quotes,
    fetch_daily,
    fetch_quotes,
)


def _status(results: list[Any]) -> None:
    print("\nSources")
    for r in results:
        n = len(r.daily) + len(r.quotes)
        print(f"  {r.source:<14} {r.status:<14} rows={n:<4} {r.detail}")


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("symbols", nargs="+")
    ap.add_argument("--days", type=int, default=10, help="calendar days back from yesterday")
    ap.add_argument("--quotes", action="store_true", help="compare latest quotes instead")
    ap.add_argument("--sources", nargs="*", choices=[s.name for s in SOURCES])
    ap.add_argument("--tol-bps", type=float, default=None, help="price tolerance in bps")
    ap.add_argument("--json", help="also write the full result to this file")
    a = ap.parse_args()
    settings = Settings()
    symbols = [s.upper() for s in a.symbols]
    qchecks: list[Any] = []
    dchecks: list[Any] = []

    if a.quotes:
        results = await fetch_quotes(settings, symbols, a.sources)
        qchecks = compare_quotes([q for r in results for q in r.quotes],
                                price_tol_bps=a.tol_bps or 100.0)  # fmt: skip
        _status(results)
        print("\nQuotes")
        for c in qchecks:
            prices = "  ".join(f"{s}={p}({c.dev_bps.get(s, '-')}bps)" for s, p in c.prices.items())
            gap = f" age-gap={c.max_age_gap_s:.0f}s" if c.max_age_gap_s is not None else ""
            print(f"  {c.symbol:<6} {c.verdict:<13} median={c.consensus}{gap}  {prices}")
    else:
        end = datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=1)
        start = end - timedelta(days=a.days)
        results = await fetch_daily(settings, symbols, start, end, a.sources)
        dchecks = compare_daily([o for r in results for o in r.daily],
                               price_tol_bps=a.tol_bps or 50.0)  # fmt: skip
        _status(results)
        print(f"\nDaily bars {start} .. {end}")
        for d in dchecks:
            flags = []
            if d.outliers:
                flags.append(f"outliers={','.join(d.outliers)}")
            if d.missing:
                flags.append(f"missing={','.join(d.missing)}")
            if d.volume_outliers:
                flags.append(f"volume={','.join(d.volume_outliers)}")
            if d.note:
                flags.append(d.note)
            print(
                f"  {d.symbol:<6} {d.session_date} {d.verdict:<13} close={d.consensus_close} "
                f"sources={len(d.closes)} {' '.join(flags)}"
            )
        bad = sum(d.verdict == "DISAGREE" for d in dchecks)
        print(f"\n{len(dchecks)} symbol-days, {bad} DISAGREE")

    if a.json:
        checks = [asdict(c) for c in qchecks] if a.quotes else [asdict(d) for d in dchecks]
        report = {"sources": [asdict(r) for r in results], "checks": checks}
        with open(a.json, "w") as fh:
            json.dump(report, fh, indent=2, default=str)
        print(f"written {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
