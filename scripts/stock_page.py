"""One stock, one page (console preview of the web page to come): options edge (rich IV,
sell-put win rate, deep OTM calls), FINRA short data and first-hand news (SEC + PR Newswire).

  uv run python scripts/stock_page.py NVDA
  uv run python scripts/stock_page.py SPY --json out.json
  uv run python scripts/stock_page.py AAPL --iv-archive data/iv   (data/iv links to the archive)

Research only: UNVERIFIED_SIGNAL, NO_ADVICE. Option chains are Yahoo (~15 min delayed)."""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
from pathlib import Path
from typing import Any

from pqp.market_data import edge_live

NO_DIR = "FLOW_DIRECTION_UNCERTAIN"  # on every row; printed once in the footer


def iv_history(archive: Path | None, symbol: str) -> list[float]:
    f = archive / "iv_daily.csv" if archive else None
    if not f or not f.exists():
        return []
    with f.open() as fh:
        return [float(r["iv30"]) for r in csv.DictReader(fh)
                if r["symbol"] == symbol and r.get("iv30")]  # fmt: skip


def pct(v: Any, nd: int = 1) -> str:
    return "-" if v is None else f"{100 * float(v):.{nd}f}%"


def num(v: Any, nd: int = 2) -> str:
    return "-" if v is None else f"{float(v):,.{nd}f}"


def show(page: dict[str, Any]) -> None:
    e, s = page["options_edge"], page["options_edge"]["summary"]
    i = e["inputs"]
    print(f"\n=== {e['symbol']}  spot {num(s['spot'])}  ({i['spot_source']})  as of {e['as_of']}")
    print(f"    flags {e['flags']}  rule {e['rule_version']}  data {e['data_flags']}")
    print(
        f"    r {pct(i['risk_free_rate'], 2)} ({i['rate_basis']}); expiries {len(i['expiries'])},"
        f" contracts {i['contracts']}, closes {i['daily_closes']}"
    )
    print(
        f"    earnings next {i['earnings_next'] or '-'} ({i['earnings_source']})  typical move "
        f"{pct(i['earnings_typical_move'])} (n={i['earnings_history_n']})"
    )
    print("\n-- Volatility")
    print(
        f"    IV30 {pct(s['iv30'])}  RV20 {pct(s['rv20'])}  RV60 {pct(s['rv60'])}  "
        f"IV30/RV20 {num(s['iv30_over_rv20'])}"
    )
    print(
        f"    25d put IV {pct(s['put25_iv'])}  25d call IV {pct(s['call25_iv'])}  "
        f"(expiry {s['expiry_30d']})"
    )
    print(
        f"    IV30 rank {pct(s['iv30_rank'])}  percentile {pct(s['iv30_percentile'])}  "
        f"[{s['iv_history_status']}, {s['iv_history_sessions']} sessions archived]"
    )
    r = e["iv_rich"]
    print(
        f"\n-- IV far above average: {len(r['rich'])} IV_RICH of {r['contracts_checked']} "
        f"checked; {r['rich_vs_rv']} with IV/RV20 >= 1.5"
    )
    for x in r["rich"][:8]:
        print(
            f"    {x['contract']:<22} IV {pct(x['iv'])} vs smile {pct(x['fair_iv'])} "
            f"z {num(x['smile_z'], 1)}  IV/IV30 {num(x['iv_over_iv30'])}  {','.join(x['flags'])}"
        )
    sp = e["sell_put"]
    print(f"\n-- Sell put win rate: {sp['verdict_counts']}")
    print(
        f"    {'contract':<22}{'days':>6}{'strike':>9}{'prem':>7}{'P_IV':>8}{'P_RV':>8}"
        f"{'edge':>8}{'EV/ct':>9}{'ann.':>8}  verdict"
    )
    for x in sp["best"][:10]:
        print(
            f"    {x['contract']:<22}{x['days']:>6.0f}{x['strike']:>9.2f}{num(x['premium']):>7}"
            f"{pct(x['p_iv']):>8}{pct(x['p_rv']):>8}{pct(x['edge']):>8}"
            f"{num(x['ev_per_contract'], 0):>9}{pct(x['annualized_yield'], 0):>8}  {x['verdict']}"
        )
    d = e["deep_otm_calls"]
    print(
        f"\n-- Deep OTM calls: {d['count']} (speculation {len(d['speculation'])}, "
        f"overpriced {len(d['overpriced'])})"
    )
    for x in (d["speculation"] or d["top_premium"])[:8]:
        print(
            f"    {x['contract']:<22} +{pct(x['otm_pct'])} delta {num(x['delta'], 3)} vol "
            f"{num(x['volume'], 0)} OI {num(x['open_interest'], 0)} premium "
            f"${num(x['premium_traded'], 0)}  {','.join(f for f in x['flags'] if f != NO_DIR)}"
        )
    sh = page["short"]
    print(
        f"\n-- Short (FINRA, {sh['flags'][0]}): short ratio last {pct(sh.get('short_ratio_last'))}"
        f"  20d avg {pct(sh.get('short_ratio_avg20'))}"
    )
    for x in (sh.get("short_interest") or [])[-3:]:
        print(
            f"    short interest {x['settlement_date']}: {num(x['short_interest'], 0)} shares,"
            f" days to cover {x['days_to_cover']}"
        )
    n = page["news"]
    print("\n-- First-hand news")
    for key in ("sec", "prnewswire"):
        for a in (n.get(key) or [])[:5]:
            print(f"    [{key}] {a['published_at']}  {a['headline'][:100]}")
    errs = {**e.get("errors", {}), **sh.get("errors", {}), **n.get("errors", {})}
    if errs:
        print(f"\n-- Inputs not available: {errs}")
    print("\nResearch only (UNVERIFIED_SIGNAL, NO_ADVICE); chains ~15 min delayed;")
    print(f"{NO_DIR}: option flow direction is unknown without trade-level data.")


async def build(symbol: str, archive: Path | None) -> dict[str, Any]:
    return {
        "options_edge": await edge_live.options_edge(
            symbol, iv30_history=iv_history(archive, symbol)
        ),
        "short": await edge_live.short_data(symbol),
        "news": await edge_live.first_news(symbol),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("symbol")
    ap.add_argument("--json", type=Path, help="also write the full result as JSON")
    ap.add_argument("--iv-archive", type=Path, help="directory with iv_daily.csv")
    a = ap.parse_args()
    page = asyncio.run(build(a.symbol.upper(), a.iv_archive))
    show(page)
    if a.json:
        a.json.write_text(json.dumps(page, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
