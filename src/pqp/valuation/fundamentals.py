"""Fundamentals ladder (rule `fundamentals-v1`, UNVALIDATED; approved 2026-12-22, design G).

Pure computation over the same SEC facts as dcf-input-v1. It answers "what is the price paying
for?" with value anchors that need no forecast, from the most conservative up:

* NCAV / share (Graham): current assets - total liabilities.
* Tangible book / share: equity - goodwill - intangibles.
* Book / share: stockholders' equity.
* EPV / share (Greenwald earnings power, no growth): mean operating income of the last 3 fiscal
  years x (1 - tax rate) / WACC, + cash and short-term investments - total debt.
* Growth premium = price - EPV / share (the part of the price that needs growth).
* Implied growth (reverse DCF, one stage): the perpetual growth g with
  FCF x (1 + g) / (WACC - g) = enterprise value (price x shares + debt - cash).

Plus a 5-year trend table (growth, margins, FCF margin, ROE, debt / equity). Every anchor carries
its formula and inputs; a missing input leaves the anchor None with the reason - nothing is
zero-filled. Shares = cover-page shares outstanding, else latest diluted weighted shares.
WACC and tax rate come from dcf-input-v1 (Base) and are passed in.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pqp.core.financial_inputs import Fact, MarketInputs
from pqp.valuation.dcf_inputs import annual_rows, debt_free, last_debt_end, total_debt

VERSION = "fundamentals-v1"
CALIBRATION = "UNVALIDATED"
TREND_YEARS = 5
EPV_YEARS = 3


@dataclass(frozen=True, slots=True)
class Anchor:
    name: str
    per_share: float | None
    formula: str
    inputs: Mapping[str, float | None] = field(default_factory=dict)
    reason: str | None = None

    def view(self) -> dict[str, Any]:
        return {"name": self.name, "per_share": _r(self.per_share), "formula": self.formula,
                "inputs": {k: _r(v) for k, v in self.inputs.items()},
                "reason": self.reason}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Fundamentals:
    version: str
    price: float | None
    shares: float | None
    shares_source: str | None
    anchors: tuple[Anchor, ...]
    growth_premium: float | None  # price - EPV per share
    implied_growth: float | None
    implied_growth_formula: str
    trend: tuple[dict[str, Any], ...]
    flags: tuple[str, ...]

    def view(self) -> dict[str, Any]:
        return {"rule_version": self.version, "calibration": CALIBRATION,
                "price": _r(self.price), "shares": self.shares,
                "shares_source": self.shares_source,
                "anchors": [a.view() for a in self.anchors],
                "growth_premium": _r(self.growth_premium),
                "implied_growth": _r(self.implied_growth, 4),
                "implied_growth_formula": self.implied_growth_formula,
                "trend": list(self.trend), "flags": list(self.flags)}  # fmt: skip


def _r(v: float | None, d: int = 4) -> float | None:
    return None if v is None else round(v, d)


def _v(row: Mapping[str, Fact], metric: str) -> float | None:
    f = row.get(metric)
    return None if f is None else f.value


def _div(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None or b == 0 else a / b


def _trend(rows: Sequence[tuple[Any, Mapping[str, Fact]]]) -> list[dict[str, Any]]:
    out = []
    for i, (end, row) in enumerate(rows[:TREND_YEARS]):
        prev = rows[i + 1][1] if i + 1 < len(rows) else None
        rev = _v(row, "revenue")
        ocf, capex = _v(row, "operating_cash_flow"), _v(row, "capex")
        fcf = None if ocf is None or capex is None else ocf - abs(capex)
        eq = _v(row, "stockholders_equity")
        eq0 = _v(prev, "stockholders_equity") if prev else None
        avg_eq = (eq + eq0) / 2 if eq is not None and eq0 is not None else eq
        debt = total_debt(row)[0]
        growth = None
        if prev is not None and (r0 := _v(prev, "revenue")):
            growth = _div(rev, r0)
            growth = None if growth is None else growth - 1
        out.append({
            "period_end": end.isoformat(),
            "revenue_growth": _r(growth),
            "gross_margin": _r(_div(_v(row, "gross_profit"), rev)),
            "operating_margin": _r(_div(_v(row, "operating_income"), rev)),
            "net_margin": _r(_div(_v(row, "net_income"), rev)),
            "fcf_margin": _r(_div(fcf, rev)),
            "roe": _r(_div(_v(row, "net_income"), avg_eq) if avg_eq and avg_eq > 0 else None),
            "debt_to_equity": _r(_div(debt, eq) if eq and eq > 0 else None),
        })  # fmt: skip
    return out


def build(
    facts: Iterable[Fact], market: MarketInputs, *, wacc: float | None, tax_rate: float | None
) -> Fundamentals:
    facts = list(facts)
    rows = annual_rows(facts)
    flags: list[str] = []
    price = market.price.value if market.price is not None else None
    if not rows:
        return Fundamentals(
            VERSION, price, None, None, (), None, None, "", (), ("NO_ANNUAL_FILINGS",)
        )
    end, latest = rows[0]
    shares, shares_source = None, None
    if market.shares_outstanding is not None and market.shares_outstanding.value > 0:
        shares, shares_source = market.shares_outstanding.value, "cover page (dei)"
    elif (w := _v(latest, "weighted_shares_diluted")) and w > 0:
        shares, shares_source = w, f"diluted weighted shares FY {end.isoformat()}"
        flags.append("SHARES_FROM_WEIGHTED_DILUTED")
    else:
        flags.append("SHARES_NOT_REPORTED")

    def anchor(name: str, total: float | None, formula: str, inputs: Mapping[str, float | None],
               missing: str) -> Anchor:  # fmt: skip
        if total is None:
            return Anchor(name, None, formula, inputs, missing)
        if shares is None:
            return Anchor(name, None, formula, inputs, "shares outstanding not reported")
        return Anchor(name, total / shares, formula, inputs)

    ca, tl = _v(latest, "current_assets"), _v(latest, "total_liabilities")
    ncav = None if ca is None or tl is None else ca - tl
    eq = _v(latest, "stockholders_equity")
    gw, ia = _v(latest, "goodwill"), _v(latest, "intangibles")
    tangible = None if eq is None else eq - (gw or 0.0) - (ia or 0.0)
    if eq is not None and gw is None and ia is None:
        flags.append("GOODWILL_INTANGIBLES_NOT_REPORTED")
    cash = _v(latest, "cash_and_equivalents")
    sti = _v(latest, "short_term_investments") or 0.0
    debt = total_debt(latest)[0]
    if debt is None and debt_free(end, last := last_debt_end(facts)):
        debt = 0.0  # same debt-free rule as dcf-input-v1
        flags.append("DEBT_ZERO_NO_DEBT_TAG_EVER" if last is None
                     else f"DEBT_ZERO_NOT_REPORTED_SINCE:{last.isoformat()}")  # fmt: skip
    ops = [o for _, r in rows[:EPV_YEARS] if (o := _v(r, "operating_income")) is not None]
    epv = None
    epv_missing = "needs operating income, tax rate, WACC, cash and total debt"
    if ops and wacc and wacc > 0 and tax_rate is not None and cash is not None and debt is not None:
        epv = (sum(ops) / len(ops)) * (1 - tax_rate) / wacc + cash + sti - debt
    if len(ops) < EPV_YEARS:
        flags.append("EPV_SHORT_HISTORY")
    anchors = (
        anchor("ncav", ncav, "(current assets - total liabilities) / shares",
               {"current_assets": ca, "total_liabilities": tl},
               "current assets or total liabilities not reported"),
        anchor("tangible_book", tangible, "(equity - goodwill - intangibles) / shares",
               {"equity": eq, "goodwill": gw, "intangibles": ia}, "equity not reported"),
        anchor("book", eq, "stockholders' equity / shares", {"equity": eq},
               "equity not reported"),
        anchor("epv", epv,
               f"(mean operating income {len(ops)}y x (1 - tax) / WACC + cash + ST investments"
               " - debt) / shares",
               {"operating_income_mean": sum(ops) / len(ops) if ops else None,
                "tax_rate": tax_rate, "wacc": wacc, "cash": cash,
                "short_term_investments": sti, "total_debt": debt}, epv_missing),
    )  # fmt: skip
    epv_ps = anchors[3].per_share
    premium = price - epv_ps if price is not None and epv_ps is not None else None

    ocf, capex = _v(latest, "operating_cash_flow"), _v(latest, "capex")
    fcf = None if ocf is None or capex is None else ocf - abs(capex)
    implied = None
    formula = "g = (EV x WACC - FCF) / (EV + FCF), EV = price x shares + debt - cash"
    if None in (price, shares, debt, cash, fcf) or not wacc:
        flags.append("IMPLIED_GROWTH_INPUTS_MISSING")
    elif fcf is not None and fcf <= 0:
        flags.append("IMPLIED_GROWTH_NEGATIVE_FCF")
    else:
        assert price is not None and shares is not None and debt is not None and cash is not None
        assert fcf is not None
        ev = price * shares + debt - cash - sti
        if ev <= 0:
            flags.append("IMPLIED_GROWTH_NEGATIVE_EV")
        else:
            implied = (ev * wacc - fcf) / (ev + fcf)
    return Fundamentals(VERSION, price, shares, shares_source, anchors, premium, implied, formula,
                        tuple(_trend(rows)), tuple(flags))  # fmt: skip


__all__ = ["VERSION", "Anchor", "Fundamentals", "build"]
