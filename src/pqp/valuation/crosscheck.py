"""Cross-check of valuation inputs against independent sources (rule `crosscheck-v1`).

Approved 2026-12-22 (design F: SEC primary, other sources only to check, 2 % threshold). Pure.

* Price: the last close used (first price source) against the close of the SAME session from
  every other price source the runtime could reach. Different sessions are not compared.
* Financials: revenue and net income of the latest SEC fiscal year against Alpha Vantage's annual
  income statement for the same fiscal year end (+-7 days).
* A difference above 2 % of the primary value is DISAGREE: the valuation is withheld (the input
  cannot be trusted). An item no second source could confirm is NOT_CHECKED: the valuation is
  shown, flagged, with lower confidence. Nothing is averaged or replaced.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pqp.core.financial_inputs import Fact, Quote
from pqp.valuation.dcf_inputs import annual_rows

VERSION = "crosscheck-v1"
THRESHOLD = 0.02
PERIOD_TOLERANCE_DAYS = 7
METRICS = ("revenue", "net_income")


@dataclass(frozen=True, slots=True)
class CheckItem:
    item: str
    primary: float | None
    primary_source: str
    other: float | None
    other_source: str | None
    difference: float | None  # |other - primary| / |primary|
    status: str  # OK / DISAGREE / NOT_CHECKED
    note: str = ""

    def view(self) -> dict[str, Any]:
        return {"item": self.item, "primary": self.primary, "primary_source": self.primary_source,
                "other": self.other, "other_source": self.other_source,
                "difference": None if self.difference is None else round(self.difference, 5),
                "status": self.status, "note": self.note}  # fmt: skip


@dataclass(frozen=True, slots=True)
class CrossCheck:
    items: tuple[CheckItem, ...]

    @property
    def blocking(self) -> bool:
        return any(i.status == "DISAGREE" for i in self.items)

    @property
    def flags(self) -> tuple[str, ...]:
        return tuple(f"CROSSCHECK_{i.status}:{i.item}" for i in self.items if i.status != "OK")

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(
            f"{i.item}: {i.primary_source} {i.primary:,.4g} vs {i.other_source} {i.other:,.4g} "
            f"({i.difference:.1%} > {THRESHOLD:.0%})"
            for i in self.items
            if i.status == "DISAGREE" and i.primary is not None and i.other is not None
            and i.difference is not None
        )  # fmt: skip

    def view(self) -> dict[str, Any]:
        return {"rule_version": VERSION, "threshold": THRESHOLD, "blocking": self.blocking,
                "items": [i.view() for i in self.items]}  # fmt: skip


def _compare(item: str, primary: float, primary_source: str,
             others: Sequence[tuple[float, str]]) -> CheckItem:  # fmt: skip
    if not others:
        return CheckItem(item, primary, primary_source, None, None, None, "NOT_CHECKED",
                         "no second source for the same period")  # fmt: skip
    worst = max(others, key=lambda o: abs(o[0] - primary))
    diff = abs(worst[0] - primary) / abs(primary) if primary else None
    status = "OK" if diff is not None and diff <= THRESHOLD else "DISAGREE"
    return CheckItem(item, primary, primary_source, worst[0], worst[1], diff, status)


def check(facts: Iterable[Fact], price: Quote | None, price_checks: Sequence[Quote],
          crosscheck_facts: Sequence[Fact]) -> CrossCheck:  # fmt: skip
    items: list[CheckItem] = []
    if price is not None:
        same = [(q.value, q.source) for q in price_checks if q.on == price.on]
        items.append(_compare("price", price.value, price.source, same))
    rows = annual_rows(facts)
    if rows:
        end, row = rows[0]
        for metric in METRICS:
            f = row.get(metric)
            if f is None:
                continue
            others = [(c.value, c.tag.split(":")[0] or "other") for c in crosscheck_facts
                      if c.metric == metric
                      and abs((c.period_end - end).days) <= PERIOD_TOLERANCE_DAYS]  # fmt: skip
            items.append(_compare(f"{metric} FY{end.isoformat()}", f.value, "sec_edgar", others))
    return CrossCheck(tuple(items))


__all__ = ["THRESHOLD", "VERSION", "CheckItem", "CrossCheck", "check"]
