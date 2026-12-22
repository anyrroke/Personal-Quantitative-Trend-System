"""Market-wide options sentiment from public Cboe data: VIX term structure, VVIX, SKEW and the
daily put/call ratios, each against its own history. No key needed.

    uv run python scripts/options_sentiment.py                 # last 60 days of put/call pages
    uv run python scripts/options_sentiment.py --days 365 --save-dir data/cboe
    uv run python scripts/options_sentiment.py --json out.json

Every put/call day is one Cboe page (~450 KB); requests are paced at 2 per second. The five index
histories are one CSV each. --save-dir writes the fetched put/call rows to a CSV (merged with
what is already there) so the history can be built up over time."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from pqp.market_data.vol_sentiment import fetch_indices, fetch_stats, snapshot
from pqp.market_data.vol_sentiment.source import make_provider

SECTIONS = ("SUM OF ALL PRODUCTS", "INDEX OPTIONS", "EQUITY OPTIONS", "EXCHANGE TRADED PRODUCTS",
            "CBOE VOLATILITY INDEX (VIX)", "SPX + SPXW + SPXO")  # fmt: skip


def save_pc(stats: list[Any], folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "cboe_put_call_daily.csv"
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    if path.exists():
        with path.open() as fh:
            for r in csv.DictReader(fh):
                rows[(r["date"], r["section"])] = r
    for s in stats:
        for sec in SECTIONS:
            v, oi = s.volume.get(sec), s.open_interest.get(sec)
            if v is None:
                continue
            rows[(s.session_date.isoformat(), sec)] = {
                "date": s.session_date.isoformat(), "section": sec,
                "call_volume": v.call, "put_volume": v.put, "put_call": v.put_call,
                "call_oi": oi.call if oi else "", "put_oi": oi.put if oi else "",
            }  # fmt: skip
    with path.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "section", "call_volume", "put_volume",
                                           "put_call", "call_oi", "put_oi"])  # fmt: skip
        w.writeheader()
        w.writerows(rows[k] for k in sorted(rows))
    return path


def load_pc(path: Path) -> dict[str, list[tuple[Any, float]]]:
    """Saved archive -> section -> [(date, put/call)], oldest first."""
    from datetime import date

    out: dict[str, list[tuple[Any, float]]] = {}
    if not path.exists():
        return out
    with path.open() as fh:
        for r in csv.DictReader(fh):
            if r["put_call"]:
                out.setdefault(r["section"], []).append(
                    (date.fromisoformat(r["date"]), float(r["put_call"]))
                )
    return {k: sorted(v) for k, v in out.items()}


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=60, help="calendar days of put/call pages")
    ap.add_argument("--window", type=int, default=252, help="history window (sessions)")
    ap.add_argument("--save-dir", help="append the put/call rows to <dir>/cboe_put_call_daily.csv")
    ap.add_argument("--json", help="write the full snapshot to this file")
    a = ap.parse_args()

    provider = make_provider()
    end = datetime.now(ZoneInfo("America/New_York")).date()
    indices = await fetch_indices(provider)
    stats = await fetch_stats(provider, end, a.days)
    pc_series = None
    if a.save_dir:  # save first, then read the whole archive so percentiles use all of it
        saved = save_pc(stats, Path(a.save_dir))
        pc_series = load_pc(saved)
    snap = snapshot(indices, stats, a.window, pc_series)

    ts = snap["term_structure"]
    if ts:
        nine = f"VIX9D {ts.vix9d}  " if ts.vix9d is not None else ""
        print(f"Term structure {ts.session_date}: {nine}VIX {ts.vix}  VIX3M {ts.vix3m}  "
              f"VIX/VIX3M {ts.vix_vix3m} -> {ts.state}"
              + (f"  VIX9D/VIX {ts.vix9d_vix}" if ts.vix9d_vix is not None else ""))  # fmt: skip
    if stats:
        last = stats[-1]
        print(f"Cboe published ratios {last.session_date}: "
              + "  ".join(f"{k.replace(' PUT/CALL RATIO', '')}={v}" for k, v in last.ratios.items()
                          if k.split(" PUT/CALL")[0] in {"TOTAL", "INDEX", "EQUITY",
                                                         "EXCHANGE TRADED PRODUCTS"}))  # fmt: skip
    print(f"\n{'reading':<12} {'as of':<11} {'value':>9} {'pctile':>7} {'z':>6} {'n':>5}  label")
    for r in snap["readings"]:
        pct = f"{r.percentile:.0f}" if r.percentile is not None else "-"
        z = f"{r.zscore:+.2f}" if r.zscore is not None else "-"
        print(f"{r.name:<12} {r.as_of!s:<11} {r.value:>9.4f} {pct:>7} {z:>6} {r.window:>5}  "
              f"{r.label}")  # fmt: skip
    print(
        f"\n{len(stats)} put/call sessions fetched; index readings use up to {a.window} sessions."
    )

    if a.save_dir:
        n = len(pc_series.get("EQUITY OPTIONS", [])) if pc_series else 0
        print(f"saved {Path(a.save_dir) / 'cboe_put_call_daily.csv'} ({n} sessions archived)")
    if a.json:
        out = {
            "term_structure": asdict(ts) if ts else None,
            "readings": [asdict(r) for r in snap["readings"]],
            "put_call_days": [{"date": s.session_date, "ratios": s.ratios} for s in stats],
        }
        Path(a.json).write_text(json.dumps(out, indent=2, default=str))
        print(f"written {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
