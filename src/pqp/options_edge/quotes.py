"""Vendor IV without a live two-sided quote is not used.

Yahoo keeps returning an `impliedVolatility` when a contract has no bid / ask (after the close,
weekends, many index options): a placeholder from its solver - powers of two such as 0.0625,
0.03125 ... 1e-5 (seen on ^SPX 2026-12-20). Deltas, smiles and win rates built on it are wrong,
so such contracts keep their price / volume / open interest but lose IV and model Greeks."""

from __future__ import annotations

from dataclasses import replace

from pqp.options_intel.contracts import ChainSnapshot, OptionContract

MIN_IV = 0.01  # below 1 % annualised: a solver placeholder, not a market
STALE_SHARE = 0.5  # more than half of the chain without quotes -> the whole chain is flagged


def has_quote(c: OptionContract) -> bool:
    return c.bid is not None and c.ask is not None and c.bid > 0 and c.ask >= c.bid


def scrub(snap: ChainSnapshot) -> tuple[ChainSnapshot, dict[str, object]]:
    """The snapshot with unusable IVs removed, and a note of what was removed."""
    out, no_quote, tiny = [], 0, 0
    for c in snap.contracts:
        iv = c.implied_volatility
        bad_quote = not has_quote(c)
        bad_iv = iv is not None and iv < MIN_IV
        if iv is not None and (bad_quote or bad_iv):
            no_quote += int(bad_quote)
            tiny += int(bad_iv and not bad_quote)
            flag = (*c.quality_flags, "IV_DROPPED_NO_QUOTE")
            c = replace(c, implied_volatility=None, delta=None, gamma=None, theta=None, vega=None,
                        rho=None, quality_flags=flag)  # fmt: skip
        out.append(c)
    total = len(snap.contracts)
    share = (no_quote + tiny) / total if total else 0.0
    flags = list(snap.flags)
    if share > STALE_SHARE:
        flags.append("QUOTES_MISSING_MOST_CHAIN")
    note: dict[str, object] = {"contracts": total, "iv_dropped_no_quote": no_quote,
                               "iv_dropped_below_1pct": tiny, "share_dropped": round(share, 4),
                               "chain_quotes_missing": share > STALE_SHARE}  # fmt: skip
    return replace(snap, contracts=tuple(out), flags=tuple(flags)), note


__all__ = ["MIN_IV", "STALE_SHARE", "has_quote", "scrub"]
