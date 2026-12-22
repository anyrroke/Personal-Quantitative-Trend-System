"""Reporting helpers (`cta-v1`): strategy comparison tables and markdown sections built from
REAL back-test outputs. A report always states its data window, symbols, costs and parameter
hash; nothing here invents a number."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pqp.strategies.cta.config import CtaConfig

COMPARE_KEYS = (
    "cagr",
    "sharpe",
    "sortino",
    "calmar",
    "max_drawdown",
    "volatility",
    "win_rate",
    "profit_factor",
    "avg_holding_sessions",
    "turnover",
    "exposure",
    "time_in_market",
    "trades",
)
PCT = {"cagr", "max_drawdown", "volatility", "win_rate", "exposure", "time_in_market"}


def fmt(k: str, v: Any) -> str:
    if v is None:
        return "—"
    if k in PCT:
        return f"{v * 100:.1f}%"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def comparison(results: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"strategy": name, **{k: r.get(k) for k in COMPARE_KEYS}} for name, r in results.items()
    ]


def table(rows: Sequence[Mapping[str, Any]], keys: Sequence[str]) -> str:
    head = "| " + " | ".join(keys) + " |\n|" + "---|" * len(keys) + "\n"
    return head + "".join("| " + " | ".join(fmt(k, r.get(k)) for k in keys) + " |\n" for r in rows)


def header(title: str, cfg: CtaConfig, meta: Mapping[str, Any]) -> str:
    lines = [
        f"# {title}",
        "",
        "- 状态: IMPLEMENTED / TESTED / PENDING REVIEW(验收由用户决定)",
        f"- 参数版本: {cfg.record()['version']}, 参数哈希 `{cfg.params_hash()}`",
    ]
    for k, v in meta.items():
        lines.append(f"- {k}: {v}")
    return "\n".join(lines) + "\n\n"


def vol_matched(
    equity: Sequence[float], target_vol: float | None, max_k: float = 10.0
) -> dict[str, Any]:
    """Scale the daily returns of `equity` so its volatility equals `target_vol` (e.g. the
    buy-and-hold volatility) and report CAGR / max drawdown of the scaled curve - a fair
    return comparison for strategies that hold far less capital than buy-and-hold."""
    import math

    r = [equity[i] / equity[i - 1] - 1 for i in range(1, len(equity)) if equity[i - 1] > 0]
    if len(r) < 2 or not target_vol:
        return {"k": None, "cagr": None, "max_drawdown": None}
    m = sum(r) / len(r)
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252)
    if sd <= 0:
        return {"k": None, "cagr": None, "max_drawdown": None}
    k = min(target_vol / sd, max_k)
    lvl, peak, mdd = 1.0, 1.0, 0.0
    for x in r:
        lvl *= max(1 + k * x, 0.0)
        peak = max(peak, lvl)
        mdd = min(mdd, lvl / peak - 1 if peak > 0 else -1.0)
    cagr = lvl ** (252 / len(r)) - 1 if lvl > 0 else -1.0
    return {"k": k, "cagr": cagr, "max_drawdown": mdd, "capped": k == max_k}
