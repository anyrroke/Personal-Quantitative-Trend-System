"""Daily implied-volatility archive (design: options-edge-and-one-page-research-design.md
section 7): one row per (session date, symbol) in <save-dir>/iv_daily.csv - IV30, ATM IV of the
~30-day expiry, 25-delta put / call IV, RV20, RV60 - from the Yahoo chain (~15 min delayed,
unofficial). IV rank / percentile need 20 archived sessions to start and 252 to be complete.

Symbols: the seed watch list's stocks and ETFs (indices have no Yahoo chain), plus one symbol
per line in <save-dir>/extra_symbols.txt, plus any given on the command line.
A rerun on the same session replaces that session's row (weekend runs repeat Friday)."""

from __future__ import annotations

import argparse
import asyncio
import csv
import sys
from pathlib import Path
from typing import Any

import yaml

from pqp.market_data import edge_live

FIELDS = (
    "session_date",
    "symbol",
    "spot",
    "iv30",
    "atm_iv_30d_expiry",
    "put25_iv",
    "call25_iv",
    "expiry_30d",
    "rv20",
    "rv60",
    "contracts",
    "as_of",
    "flags",
    "errors",
)
SEED = Path(__file__).resolve().parents[1] / "config" / "watchlist.seed.yaml"


def seed_symbols(path: Path = SEED) -> list[str]:
    if not path.exists():
        return []
    data = yaml.safe_load(path.read_text())
    return [
        i["symbol"] for i in data.get("instruments", []) if i.get("asset_type") in ("STOCK", "ETF")
    ]


def merge(path: Path, rows: list[dict[str, Any]]) -> int:
    old: dict[tuple[str, str], dict[str, Any]] = {}
    if path.exists():
        with path.open() as fh:
            old = {(r["session_date"], r["symbol"]): r for r in csv.DictReader(fh)}
    for r in rows:
        if r.get("session_date") and r.get("iv30") is not None:
            old[(r["session_date"], r["symbol"])] = {k: r.get(k) for k in FIELDS}
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(old[k] for k in sorted(old))
    tmp.replace(path)
    return len(old)


async def collect(symbols: list[str]) -> list[dict[str, Any]]:
    rows = []
    for s in symbols:
        try:
            rows.append(await edge_live.iv_snapshot(s))
            r = rows[-1]
            print(f"{s:<6} {r['session_date']} IV30 {r['iv30']} RV20 {r['rv20']}")
        except Exception as exc:  # one symbol failing never stops the archive
            print(f"{s:<6} FAILED {type(exc).__name__}: {str(exc)[:120]}")
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--save-dir", type=Path, required=True)
    ap.add_argument("--no-seed", action="store_true", help="only the given / extra symbols")
    a = ap.parse_args()
    a.save_dir.mkdir(parents=True, exist_ok=True)
    extra = a.save_dir / "extra_symbols.txt"
    syms = [] if a.no_seed else seed_symbols()
    if extra.exists():
        syms += [
            ln.strip().upper()
            for ln in extra.read_text().splitlines()
            if ln.strip() and not ln.startswith("#")
        ]
    syms += [s.upper() for s in a.symbols]
    syms = list(dict.fromkeys(syms))
    rows = asyncio.run(collect(syms))
    n = merge(a.save_dir / "iv_daily.csv", rows)
    ok = sum(1 for r in rows if r.get("iv30") is not None)
    print(f"archived {ok}/{len(syms)} symbols; iv_daily.csv now has {n} rows")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
