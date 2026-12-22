"""Latest news (or any real-time web search) through the Perplexity Search API.

    uv run python scripts/perplexity_news.py AAPL NVDA
    uv run python scripts/perplexity_news.py --query "Fed rate decision" --recency hour

Each symbol or query is one paid request ($0.005). Needs PERPLEXITY_API_KEY in .env."""

from __future__ import annotations

import argparse
import asyncio
import importlib

from pqp.core.config import Settings


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("symbols", nargs="*")
    ap.add_argument("--query", help="free-text search instead of symbol news")
    ap.add_argument("--recency", default="day", choices=["hour", "day", "week", "month", "year"])
    ap.add_argument("--limit", type=int, default=10)
    a = ap.parse_args()
    mod = importlib.import_module("pqp.market_data.providers.news_perplexity")
    p = mod.PerplexityNewsProvider(Settings())
    if a.query:
        for r in await p.search(a.query, max_results=a.limit, recency=a.recency):
            print(f"{r.day or '----------'}  {r.title}\n            {r.url}")
        return 0
    batch = await p.fetch_news(a.symbols, a.limit)
    for art in batch.articles:
        day = art.published_at.date() if art.published_at else "----------"
        syms = ",".join(art.related_symbols)
        print(f"{day}  [{syms}] {art.headline}\n            {art.source_name}  {art.article_url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
