"""Automatic DCF inputs from reported financials (C-3, rule `dcf-input-v1`, UNVALIDATED).

Approved 2026-12-22 (design F, buy-sell-hint-and-symbol-search-design.md). Pure computation: the
caller hands in reported facts (SEC EDGAR XBRL, one row per filing / metric / period) and real
market inputs (price, 10-year Treasury yield, beta); nothing here touches the network.

Rules
* Annual periods only (10-K fiscal years). For each fiscal year end the value from the latest
  filing that reported it is used (restatements win); its filing time is the Datum's
  published_at / known_at, so the Phase 6 point-in-time view can still exclude future data.
* Derived values carry their formula in `Datum.vintage` (fcf-v1, debt-v1, wc-v1, tax-v1) and are
  computed only when every component exists for the same period. Nothing is zero-filled.
* Forecast assumptions are derived by fixed formulas (below). They are assumptions, not data:
  each one is returned with its formula and inputs so the page can show the chain.

dcf-input-v1 (Base; Bear / Bull offsets in brackets)
* 5 forecast years. Revenue growth years 1-2 = revenue CAGR over the last 3 fiscal years (fewer
  when history is shorter, flagged SHORT_HISTORY) [-5 pp / +5 pp]; analyst consensus is not
  available on the configured plans (FMP 402) so the history rule applies. The growth input is
  limited to +-50 % a year (the engine's EXTREME_GROWTH bound), flagged GROWTH_LIMITED.
  Years 3-5 converge linearly to the terminal growth.
* Operating margin = mean of the last 3 fiscal years [min / max of those years].
* D&A and capex as % of revenue = 3-year means. Working capital as % of incremental revenue =
  3-year mean of change in operating working capital (excl. cash, short-term investments and
  current debt) / change in revenue; negative or missing -> 0
  (flagged NWC_ZERO).
* Tax rate = mean effective rate of the last 3 years (income tax / pre-tax income, positive
  pre-tax only), limited to 10 %-30 %; none -> US federal statutory 21 % (flagged).
* WACC: cost of equity = DGS10 + beta x ERP (ERP fixed 5.0 %, approved option a); cost of debt
  = interest expense / total debt (latest year), after tax; else DGS10 (flagged); market-value
  weights (price x diluted shares vs total debt) [+1 pp / -1 pp].
* Terminal growth = min(DGS10, 3.0 %), at least 1.5 % [-0.5 pp / +0.5 pp].
* v1.1 (approved 2026-12-22): capex / revenue moves linearly from the 3-year mean in forecast
  year 1 to D&A / revenue x (1 + terminal growth) in the last year - the steady state the Gordon
  terminal value assumes (capex replaces depreciation, plus the growth). Before v1.1 a historical
  capex far above D&A (MU 33 % vs 20 %) stayed forever and made terminal FCF negative.
* No exit multiple. Not applicable: financials (SIC 6000-6799: banks, insurers, brokers, REITs)
  and three years of negative free cash flow.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from itertools import pairwise

from pqp.core.enums import AssetType
from pqp.core.financial_inputs import (
    Fact,
    FinancialsBundle,
    MarketInputs,
    Quote,
    beta_from_closes,
    price_near,
)
from pqp.valuation.contract import Datum, FinancialPeriod, ValuationInput
from pqp.valuation.dcf import DCFAssumptions
from pqp.valuation.scenarios import Scenario

VERSION = "dcf-input-v1.1"  # v1.1 (approved 2026-12-22): capex converges to D&A
CALIBRATION = "UNVALIDATED"
SOURCE = "sec_edgar"
FORECAST_YEARS = 5
HISTORY_YEARS = 3
ERP = 0.05  # equity risk premium, fixed (approved 2026-12-22, option a)
GROWTH_SPREAD = 0.05
WACC_SPREAD = 0.01
TERMINAL_SPREAD = 0.005
TERMINAL_CAP, TERMINAL_FLOOR = 0.03, 0.015
GROWTH_LIMIT = 0.5
TAX_RANGE = (0.10, 0.30)
STATUTORY_TAX = 0.21
FINANCIAL_SIC = (6000, 6799)
ANNUAL_DAYS = (350, 380)


@dataclass(frozen=True, slots=True)
class Assumption:
    name: str
    base: float | None
    bear: float | None
    bull: float | None
    formula: str
    inputs: Mapping[str, object] = field(default_factory=dict)

    def view(self) -> dict[str, object]:
        return {"name": self.name, "base": _r(self.base), "bear": _r(self.bear),
                "bull": _r(self.bull), "formula": self.formula,
                "inputs": dict(self.inputs)}  # fmt: skip


def _r(v: float | None) -> float | None:
    return None if v is None else round(v, 6)


@dataclass(frozen=True, slots=True)
class DcfInputs:
    input: ValuationInput
    bear: Scenario
    base: Scenario
    bull: Scenario
    assumptions: tuple[Assumption, ...]
    flags: tuple[str, ...]
    applicable: bool
    reasons: tuple[str, ...]
    years: tuple[date, ...]  # fiscal year ends used, newest first
    version: str = VERSION
    calibration: str = CALIBRATION


# ---------------------------------------------------------------- annual table
def _annual(f: Fact) -> bool:
    if f.period_start is None:
        return False
    return ANNUAL_DAYS[0] <= (f.period_end - f.period_start).days <= ANNUAL_DAYS[1]


def _latest(facts: Iterable[Fact]) -> dict[tuple[str, date], Fact]:
    """(metric, period_end) -> the fact from the most recent filing (restatement wins)."""
    out: dict[tuple[str, date], Fact] = {}
    for f in facts:
        key = (f.metric, f.period_end)
        if key not in out or f.published_at > out[key].published_at:
            out[key] = f
    return out


def _datum(f: Fact, vintage: str | None = None) -> Datum:
    return Datum(f.value, f.period_end, f.published_at, f.known_at or f.published_at,
                 vintage or (f.tag or None), SOURCE, None, "VALID")  # fmt: skip


def _derived(value: float, parts: Sequence[Fact], formula: str) -> Datum:
    last = max(parts, key=lambda p: p.published_at)
    return Datum(value, last.period_end, last.published_at, last.known_at or last.published_at,
                 formula, f"{SOURCE} (derived)", None, "VALID")  # fmt: skip


FLOW = ("revenue", "gross_profit", "operating_income", "net_income", "eps_diluted", "eps_basic",
        "operating_cash_flow", "capex", "depreciation_amortization", "depreciation",
        "amortization_intangibles", "pretax_income",
        "income_tax_expense", "interest_expense", "research_development",
        "weighted_shares_diluted", "weighted_shares_basic")  # fmt: skip
STOCK = (
    "cash_and_equivalents", "current_assets", "current_liabilities", "long_term_debt",
    "long_term_debt_noncurrent", "long_term_debt_current", "short_term_borrowings",
    "short_term_investments", "shares_outstanding_balance", "total_assets", "total_liabilities",
    "stockholders_equity", "goodwill", "intangibles", "inventory", "receivables",
)  # fmt: skip


def annual_rows(facts: Iterable[Fact]) -> list[tuple[date, dict[str, Fact]]]:
    """Fiscal years (newest first): reported annual flows plus the balance sheet at year end."""
    facts = list(facts)
    flows = _latest(f for f in facts if f.metric in FLOW and _annual(f))
    stocks = _latest(f for f in facts if f.metric in STOCK and f.period_start is None)
    ends = sorted({end for (m, end) in flows if m == "revenue"}, reverse=True)
    rows = []
    for end in ends:
        row = {m: f for (m, e), f in flows.items() if e == end}
        row.update({m: f for (m, e), f in stocks.items() if e == end})
        if "depreciation_amortization" not in row and (dep := row.get("depreciation")):
            row["depreciation_amortization"] = _da_v1(dep, row.get("amortization_intangibles"))
        rows.append((end, row))
    return rows


def _da_v1(dep: Fact, amort: Fact | None) -> Fact:
    """da-v1: no combined D&A tag reported -> Depreciation + AmortizationOfIntangibleAssets
    (amortization only when reported for the same year). Known at the later of the two."""
    parts = [dep, *([amort] if amort is not None else [])]
    last = max(parts, key=lambda f: f.published_at)
    tag = "derived:da-v1 = " + " + ".join(f.tag for f in parts)
    return Fact("depreciation_amortization", dep.period_end, sum(f.value for f in parts),
                last.published_at, last.known_at, dep.period_start, tag)  # fmt: skip


DEBT_FREE_AFTER_DAYS = 730
DEBT_METRICS = frozenset({"long_term_debt", "long_term_debt_noncurrent", "long_term_debt_current",
                          "short_term_borrowings"})  # fmt: skip


def last_debt_end(facts: Iterable[Fact]) -> date | None:
    """Period end of the latest reported debt tag (None: never reported)."""
    ends = [f.period_end for f in facts if f.metric in DEBT_METRICS]
    return max(ends) if ends else None


def debt_free(end: date, last_debt: date | None) -> bool:
    """A company with borrowings must report them (US GAAP): a year with no debt tag is read as
    debt-free only when no debt was reported for 2+ years before it (or ever)."""
    return last_debt is None or (end - last_debt).days >= DEBT_FREE_AFTER_DAYS


def total_debt(row: Mapping[str, Fact]) -> tuple[float | None, list[Fact], list[str]]:
    """debt-v1 (dcf-input-v1 reading): long-term debt incl. current maturities, plus short-term
    borrowings when reported. Not reported at all -> unknown (never 0)."""
    flags: list[str] = []
    parts: list[Fact] = []
    if (ltd := row.get("long_term_debt")) is not None:
        value, parts = ltd.value, [ltd]
    elif (nc := row.get("long_term_debt_noncurrent")) is not None:
        cur = row.get("long_term_debt_current")
        value, parts = nc.value + (cur.value if cur else 0.0), [nc, *([cur] if cur else [])]
        if cur is None:
            flags.append("DEBT_CURRENT_PORTION_NOT_REPORTED")
    else:
        return None, [], ["DEBT_NOT_REPORTED"]
    if (stb := row.get("short_term_borrowings")) is not None:
        value += stb.value
        parts.append(stb)
    else:
        flags.append("SHORT_TERM_BORROWINGS_NOT_REPORTED")
    return value, parts, flags


def operating_wc(row: Mapping[str, Fact]) -> float | None:
    """wc-op-v1: (current assets - cash - short-term investments) - (current liabilities -
    current debt). Cash and debt belong to the capital structure, not to operations; a missing
    cash / liability total -> None, a missing investment / current-debt line counts as none."""
    ca, cl, cash = (row.get("current_assets"), row.get("current_liabilities"),
                    row.get("cash_and_equivalents"))  # fmt: skip
    if ca is None or cl is None or cash is None:
        return None
    sti = row.get("short_term_investments")
    debt = sum(f.value for m in ("long_term_debt_current", "short_term_borrowings")
               if (f := row.get(m)) is not None)  # fmt: skip
    return (ca.value - cash.value - (sti.value if sti else 0.0)) - (cl.value - debt)


def period_values(row: Mapping[str, Fact]) -> tuple[dict[str, Datum], list[str]]:
    v: dict[str, Datum] = {}
    flags: list[str] = []
    direct = {"revenue": "revenue", "gross_profit": "gross_profit",
              "operating_income": "operating_income", "net_income": "net_income",
              "eps_diluted": "eps_diluted", "eps": "eps_basic",
              "operating_cash_flow": "operating_cash_flow", "capex": "capex",
              "depreciation_amortization": "depreciation_amortization",
              "shares_outstanding": "shares_outstanding_balance",
              "diluted_shares": "weighted_shares_diluted",
              "book_equity": "stockholders_equity"}  # fmt: skip
    for name, metric in direct.items():
        if (f := row.get(metric)) is not None:
            v[name] = _datum(f)
    # cash-v1: net debt uses cash + short-term investments (marketable securities), the usual
    # street reading; cash alone when no short-term investments are reported
    cash, sti = row.get("cash_and_equivalents"), row.get("short_term_investments")
    if cash is not None and sti is not None:
        v["cash"] = _derived(cash.value + sti.value, [cash, sti], "cash-v1: cash + ST investments")
    elif cash is not None:
        v["cash"] = _datum(cash)
    ocf, capex = row.get("operating_cash_flow"), row.get("capex")
    if ocf is not None and capex is not None:
        v["free_cash_flow"] = _derived(ocf.value - abs(capex.value), [ocf, capex], "fcf-v1")
    debt, parts, debt_flags = total_debt(row)
    flags += debt_flags
    if debt is not None:
        v["total_debt"] = _derived(debt, parts, "debt-v1")
    ca, cl = row.get("current_assets"), row.get("current_liabilities")
    if ca is not None and cl is not None:
        v["working_capital"] = _derived(ca.value - cl.value, [ca, cl], "wc-v1")
    tax, pre = row.get("income_tax_expense"), row.get("pretax_income")
    if tax is not None and pre is not None and pre.value > 0:
        v["tax_rate"] = _derived(tax.value / pre.value, [tax, pre], "tax-v1: tax / pre-tax")
    return v, flags


# ---------------------------------------------------------------- assumptions
def _mean(xs: Sequence[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def _ratio(row: Mapping[str, Fact], num: str, den: str = "revenue") -> float | None:
    n, d = row.get(num), row.get(den)
    return n.value / d.value if n is not None and d is not None and d.value > 0 else None


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def financial_sic(sic: str | None) -> bool:
    try:
        return sic is not None and FINANCIAL_SIC[0] <= int(sic) <= FINANCIAL_SIC[1]
    except ValueError:
        return False


def build(
    symbol: str,
    facts: Iterable[Fact],
    market: MarketInputs,
    *,
    sic: str | None = None,
    sector: str | None = None,
    as_of: datetime | None = None,
) -> DcfInputs:
    facts = list(facts)
    rows = annual_rows(facts)
    last_debt = last_debt_end(facts)  # debt-free rule: see debt_free() - flagged

    if as_of is not None:
        rows = [(e, r) for e, r in rows if e <= as_of.date()]
    flags: list[str] = []
    reasons: list[str] = []
    periods = []
    for end, row in rows[:5]:
        values, f = period_values(row)
        if "total_debt" not in values and "revenue" in row and debt_free(end, last_debt):
            since = "any filing" if last_debt is None else f"{last_debt.isoformat()}"
            values["total_debt"] = _derived(0.0, [row["revenue"]],
                                            f"debt-v1z: no debt tag since {since}")  # fmt: skip
            f = [x for x in f if x != "DEBT_NOT_REPORTED"]
            f.append("DEBT_ZERO_NO_DEBT_TAG_EVER" if last_debt is None
                     else f"DEBT_ZERO_NOT_REPORTED_SINCE:{last_debt.isoformat()}")  # fmt: skip
        if end == (rows[0][0] if rows else None):
            flags += f
        periods.append(FinancialPeriod(end, values, f"FY{end.year}"))
    mkt: dict[str, Datum] = {}
    if (p := market.price) is not None:
        mkt["price"] = Datum(p.value, p.on, None, p.received_at, None, p.source, p.received_at,
                             "VALID")  # fmt: skip
    if (p := market.price_1y_ago) is not None:
        mkt["price_1y_ago"] = Datum(p.value, p.on, None, p.received_at, None, p.source,
                                    p.received_at, "VALID")  # fmt: skip
    if (s := market.shares_outstanding) is not None:
        mkt["shares_outstanding"] = _datum(s, "dei:EntityCommonStockSharesOutstanding")
    inp = ValuationInput(symbol, AssetType.STOCK, "USD", tuple(periods), mkt, sector)

    recent = [r for _, r in rows[: HISTORY_YEARS + 1]]
    hist = recent[:HISTORY_YEARS]
    applicable = True
    if financial_sic(sic):
        applicable = False
        reasons.append(f"SIC {sic}: financial company - free-cash-flow DCF not applicable")
    fcfs = [r["operating_cash_flow"].value - abs(r["capex"].value) for r in hist
            if "operating_cash_flow" in r and "capex" in r]  # fmt: skip
    if len(fcfs) == HISTORY_YEARS and all(x < 0 for x in fcfs):
        applicable = False
        reasons.append("free cash flow negative in each of the last 3 fiscal years")
    if len(rows) < 2:
        reasons.append(f"{len(rows)} fiscal year(s) reported; at least 2 are needed")

    a: list[Assumption] = []
    # growth
    revs = [(e, r["revenue"].value) for e, r in rows[: HISTORY_YEARS + 1]]
    g: float | None = None
    if len(revs) >= 2 and revs[-1][1] > 0 and revs[0][1] > 0:
        years = len(revs) - 1
        if years < HISTORY_YEARS:
            flags.append("SHORT_HISTORY")
        raw = (revs[0][1] / revs[-1][1]) ** (1 / years) - 1
        g = _clamp(raw, -GROWTH_LIMIT, GROWTH_LIMIT)
        if g != raw:
            flags.append("GROWTH_LIMITED")
        a.append(Assumption("revenue_growth_y1_2", g, g - GROWTH_SPREAD, g + GROWTH_SPREAD,
                            f"revenue CAGR over {years} fiscal years, limited to +-50 %",
                            {"from": f"FY{revs[-1][0].year} {revs[-1][1]:.0f}",
                             "to": f"FY{revs[0][0].year} {revs[0][1]:.0f}",
                             "raw_cagr": round(raw, 6)}))  # fmt: skip
    # margins and ratios
    margins = [m for r in hist if (m := _ratio(r, "operating_income")) is not None]
    om = _mean(margins)
    if om is not None:
        a.append(Assumption("operating_margin", om, min(margins), max(margins),
                            "mean of the last 3 fiscal years [min / max]",
                            {"years": [round(m, 4) for m in margins]}))  # fmt: skip
    da = _mean([x for r in hist if (x := _ratio(r, "depreciation_amortization")) is not None])
    cx = [abs(r["capex"].value) / r["revenue"].value for r in hist
          if "capex" in r and r["revenue"].value > 0]  # fmt: skip
    capex = _mean(cx)
    if da is not None:
        a.append(Assumption("da_pct_revenue", da, da, da, "3-year mean of D&A / revenue"))
    if capex is not None:
        a.append(Assumption("capex_pct_revenue", capex, capex, capex,
                            "3-year mean of capex / revenue"))  # fmt: skip
    nwc_obs = []
    for new, old in pairwise(recent):
        w_new, w_old = operating_wc(new), operating_wc(old)
        if w_new is None or w_old is None:
            continue
        dwc, drev = w_new - w_old, new["revenue"].value - old["revenue"].value
        if drev != 0:
            nwc_obs.append(dwc / drev)
    nwc = _mean(nwc_obs)
    if nwc is None or nwc < 0:
        flags.append("NWC_ZERO")
        nwc = 0.0
    a.append(Assumption("nwc_pct_incremental_revenue", nwc, nwc, nwc,
                        "3-year mean of change in operating working capital (wc-op-v1: excl. cash, "
                        "short-term investments, current debt) / change in revenue; "
                        "negative or missing -> 0",
                        {"observations": [round(x, 4) for x in nwc_obs]}))  # fmt: skip
    taxes = [r["income_tax_expense"].value / r["pretax_income"].value for r in hist
             if "income_tax_expense" in r and "pretax_income" in r
             and r["pretax_income"].value > 0]  # fmt: skip
    if taxes:
        tax = _clamp(sum(taxes) / len(taxes), *TAX_RANGE)
        tax_formula = "3-year mean effective rate, limited to 10 %-30 %"
    else:
        tax, tax_formula = STATUTORY_TAX, "no usable effective rate: US federal statutory 21 %"
        flags.append("TAX_RATE_STATUTORY_FALLBACK")
    a.append(Assumption("tax_rate", tax, tax, tax, tax_formula,
                        {"years": [round(t, 4) for t in taxes]}))  # fmt: skip
    # discount rates
    rf = market.risk_free.value if market.risk_free is not None else None
    beta = market.beta.value if market.beta is not None else None
    tg = wacc = None
    if rf is None:
        reasons.append("10-year Treasury yield (FRED DGS10) unavailable")
    else:
        tg = max(min(rf, TERMINAL_CAP), TERMINAL_FLOOR)
        a.append(Assumption("terminal_growth", tg, tg - TERMINAL_SPREAD, tg + TERMINAL_SPREAD,
                            "min(DGS10, 3.0 %), at least 1.5 %", {"dgs10": rf}))  # fmt: skip
        if da is not None:
            a.append(Assumption("capex_terminal_pct_revenue", da * (1 + tg),
                                da * (1 + tg - TERMINAL_SPREAD), da * (1 + tg + TERMINAL_SPREAD),
                                "v1.1: capex / revenue in the last forecast year = D&A / revenue"
                                " x (1 + terminal growth); years 1-5 move linearly from the"
                                " 3-year mean", {"da_pct_revenue": da,
                                                 "capex_pct_revenue_y1": capex}))  # fmt: skip
    if beta is None:
        reasons.append("beta unavailable")
    if rf is not None and beta is not None and rows:
        latest = rows[0][1]
        ke = rf + beta * ERP
        debt, _, _ = total_debt(latest)
        debt_zero = debt is None and debt_free(rows[0][0], last_debt)
        if debt_zero:
            debt = 0.0
        interest = latest.get("interest_expense")
        if debt and interest is not None and debt > 0:
            kd, kd_note = interest.value / debt, "interest expense / total debt"
        else:
            kd, kd_note = rf, "no interest expense or debt reported: DGS10"
            flags.append("COST_OF_DEBT_RISK_FREE")
        price = market.price.value if market.price is not None else None
        shares = latest.get("weighted_shares_diluted")
        equity = price * shares.value if price is not None and shares is not None else None
        if equity is None or equity <= 0:
            reasons.append("market value of equity unavailable (price or diluted shares)")
        else:
            d = debt or 0.0
            if debt is None:
                flags.append("WACC_WITHOUT_DEBT")
            elif debt_zero:
                flags = [x for x in flags if x != "COST_OF_DEBT_RISK_FREE"]
            wacc = equity / (equity + d) * ke + d / (equity + d) * kd * (1 - tax)
            a.append(Assumption("wacc", wacc, wacc + WACC_SPREAD, wacc - WACC_SPREAD,
                                "E/(D+E) x (DGS10 + beta x 5.0 % ERP) + D/(D+E) x Kd x (1 - tax)",
                                {"dgs10": rf, "beta": beta, "erp": ERP,
                                 "cost_of_equity": round(ke, 6), "cost_of_debt": round(kd, 6),
                                 "cost_of_debt_rule": kd_note, "equity": round(equity),
                                 "debt": None if debt is None else round(debt)}))  # fmt: skip

    def scenario(name: str, pick: int) -> Scenario:
        values = {x.name: (x.base, x.bear, x.bull)[pick] for x in a}
        need = ("revenue_growth_y1_2", "operating_margin", "da_pct_revenue", "capex_pct_revenue",
                "wacc", "terminal_growth")  # fmt: skip
        if not applicable or any(values.get(k) is None for k in need):
            return Scenario(name)
        g1, t = float(values["revenue_growth_y1_2"]), float(values["terminal_growth"])  # type: ignore[arg-type]
        path = (g1, g1, *(g1 + (t - g1) * k / 3 for k in (1, 2, 3)))
        m = float(values["operating_margin"])  # type: ignore[arg-type]
        c1 = float(values["capex_pct_revenue"])  # type: ignore[arg-type]
        c_end = float(values["da_pct_revenue"]) * (1 + t)  # type: ignore[arg-type]
        last = FORECAST_YEARS - 1
        capex_path = tuple(c1 + (c_end - c1) * k / last for k in range(FORECAST_YEARS))
        dcf = DCFAssumptions(path, (m,) * FORECAST_YEARS, float(values["da_pct_revenue"]),  # type: ignore[arg-type]
                             float(values["capex_pct_revenue"]),  # type: ignore[arg-type]
                             float(values["nwc_pct_incremental_revenue"]),  # type: ignore[arg-type]
                             float(values["wacc"]), t, float(values["tax_rate"]),  # type: ignore[arg-type]
                             f"{VERSION} {name}", capex_path)  # fmt: skip
        return Scenario(name, dcf, None, (), f"{VERSION}: derived from SEC filings")

    missing = [k for k in ("revenue_growth_y1_2", "operating_margin", "da_pct_revenue",
                           "capex_pct_revenue") if k not in {x.name for x in a}]  # fmt: skip
    reasons += [f"assumption {k} not derivable (input missing in the filings)" for k in missing]
    return DcfInputs(inp, scenario("BEAR", 1), scenario("BASE", 0), scenario("BULL", 2), tuple(a),
                     tuple(dict.fromkeys(flags)), applicable, tuple(reasons),
                     tuple(e for e, _ in rows[:5]))  # fmt: skip


__all__ = [
    "CALIBRATION",
    "ERP",
    "VERSION",
    "Assumption",
    "DcfInputs",
    "Fact",
    "FinancialsBundle",
    "MarketInputs",
    "Quote",
    "annual_rows",
    "beta_from_closes",
    "build",
    "financial_sic",
    "operating_wc",
    "period_values",
    "price_near",
    "total_debt",
]  # fmt: skip
