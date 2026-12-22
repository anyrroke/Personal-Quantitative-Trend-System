"""Standard financial metrics and their US-GAAP / DEI tag mapping (versioned).

Rules (sec-metric-map-v2; v1 plus the fields valuation / fundamentals need):
* Each metric lists candidate tags in priority order. Within one filing and one period the
  first candidate that is present wins; the others are kept as alternates, never added or
  mixed. Tags with a different meaning (e.g. ProfitLoss incl. minority interest, cash incl.
  restricted cash) are deliberately NOT candidates.
* A metric whose value cannot be identified unambiguously is left absent, never estimated.
* Derived metrics carry an explicit formula id; components must come from the same filing
  and the same period.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from pqp.core.enums import StatementType

METRIC_MAP_VERSION = "sec-metric-map-v2"  # v2 (2026-12-22): valuation / fundamentals fields added


class ValueKind(StrEnum):
    DURATION = "DURATION"  # flow over a period (income / cash flow)
    INSTANT = "INSTANT"  # stock at a date (balance sheet, shares outstanding)


class UnitKind(StrEnum):
    CURRENCY = "CURRENCY"
    PER_SHARE = "PER_SHARE"
    SHARES = "SHARES"


@dataclass(frozen=True, slots=True)
class MetricDefinition:
    name: str
    statement: StatementType
    kind: ValueKind
    unit_kind: UnitKind
    candidates: tuple[tuple[str, str], ...]  # (taxonomy, tag) in priority order
    additive: bool  # quarters may be summed / differenced (TTM, Q from YTD)
    description: str


def _m(
    name: str, statement: StatementType, kind: ValueKind, unit: UnitKind,
    tags: tuple[str, ...], additive: bool, description: str, taxonomy: str = "us-gaap",
) -> MetricDefinition:  # fmt: skip
    return MetricDefinition(
        name, statement, kind, unit, tuple((taxonomy, t) for t in tags), additive, description
    )


D, INST = ValueKind.DURATION, ValueKind.INSTANT
CUR, PS, SH = UnitKind.CURRENCY, UnitKind.PER_SHARE, UnitKind.SHARES
INC, BAL, CF, OTH = (StatementType.INCOME, StatementType.BALANCE, StatementType.CASHFLOW,
                     StatementType.OTHER)  # fmt: skip

METRICS: Mapping[str, MetricDefinition] = MappingProxyType({m.name: m for m in (
    _m("revenue", INC, D, CUR, ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
       "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet"), True,
       "Total revenue as reported; the tag actually used is recorded"),
    _m("gross_profit", INC, D, CUR, ("GrossProfit",), True, "Gross profit"),
    _m("operating_income", INC, D, CUR, ("OperatingIncomeLoss",), True, "Operating income (loss)"),
    _m("net_income", INC, D, CUR, ("NetIncomeLoss",), True,
       "Net income attributable to the parent (excludes non-controlling interest)"),
    _m("eps_basic", INC, D, PS, ("EarningsPerShareBasic",), False, "Basic EPS (not additive)"),
    _m("eps_diluted", INC, D, PS, ("EarningsPerShareDiluted",), False,
       "Diluted EPS (not additive)"),
    _m("operating_cash_flow", CF, D, CUR, ("NetCashProvidedByUsedInOperatingActivities",), True,
       "Net cash from operating activities"),
    _m("capex", CF, D, CUR, ("PaymentsToAcquirePropertyPlantAndEquipment",
       "PaymentsToAcquireProductiveAssets"), True,
       "Purchases of property, plant and equipment (reported as a positive outflow); v2 second "
       "candidate (productive assets: PP&E plus intangibles, e.g. NVIDIA) - conservative for FCF"),
    _m("cash_and_equivalents", BAL, INST, CUR, ("CashAndCashEquivalentsAtCarryingValue",), False,
       "Cash and cash equivalents (restricted cash excluded)"),
    _m("current_assets", BAL, INST, CUR, ("AssetsCurrent",), False, "Total current assets"),
    _m("current_liabilities", BAL, INST, CUR, ("LiabilitiesCurrent",), False,
       "Total current liabilities"),
    _m("long_term_debt", BAL, INST, CUR, ("LongTermDebt",), False,
       "Long-term debt including current maturities"),
    _m("long_term_debt_noncurrent", BAL, INST, CUR, ("LongTermDebtNoncurrent",), False,
       "Long-term debt, non-current portion"),
    _m("long_term_debt_current", BAL, INST, CUR, ("LongTermDebtCurrent",), False,
       "Current maturities of long-term debt"),
    _m("short_term_borrowings", BAL, INST, CUR, ("ShortTermBorrowings",), False,
       "Short-term borrowings"),
    _m("shares_outstanding_balance", BAL, INST, SH, ("CommonStockSharesOutstanding",), False,
       "Common shares outstanding at the balance-sheet date"),
    _m("shares_outstanding_cover", OTH, INST, SH, ("EntityCommonStockSharesOutstanding",), False,
       "Shares outstanding on the filing cover page (a different date from the balance sheet)",
       taxonomy="dei"),
    _m("weighted_shares_basic", INC, D, SH, ("WeightedAverageNumberOfSharesOutstandingBasic",),
       False, "Weighted average basic shares"),
    _m("weighted_shares_diluted", INC, D, SH, ("WeightedAverageNumberOfDilutedSharesOutstanding",),
       False, "Weighted average diluted shares"),
    # ---- v2: valuation (dcf-input-v1) and fundamentals (fundamentals-v1) inputs ----
    _m("depreciation_amortization", CF, D, CUR, ("DepreciationDepletionAndAmortization",
       "DepreciationAndAmortization", "DepreciationAmortizationAndAccretionNet"), True,
       "Depreciation and amortization (cash-flow statement add-back)"),
    # filers without a combined D&A tag (MSFT) - dcf-input-v1 derives da-v1 = sum of both
    _m("depreciation", CF, D, CUR, ("Depreciation",), True, "Depreciation"),
    _m("amortization_intangibles", CF, D, CUR, ("AmortizationOfIntangibleAssets",), True,
       "Amortization of intangible assets"),
    _m("pretax_income", INC, D, CUR,
       ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments"),
       True, "Income from continuing operations before income taxes"),
    _m("income_tax_expense", INC, D, CUR, ("IncomeTaxExpenseBenefit",), True,
       "Income tax expense (benefit)"),
    _m("interest_expense", INC, D, CUR, ("InterestExpense", "InterestExpenseNonoperating",
       "InterestExpenseDebt"), True, "Interest expense"),
    _m("research_development", INC, D, CUR, ("ResearchAndDevelopmentExpense",), True,
       "Research and development expense"),
    _m("short_term_investments", BAL, INST, CUR, ("ShortTermInvestments",
       "MarketableSecuritiesCurrent", "AvailableForSaleSecuritiesDebtSecuritiesCurrent",
       "DebtSecuritiesCurrent"), False,  # DebtSecuritiesCurrent: NVDA FY2026
       "Short-term investments / marketable securities (current)"),
    _m("total_assets", BAL, INST, CUR, ("Assets",), False, "Total assets"),
    _m("total_liabilities", BAL, INST, CUR, ("Liabilities",), False, "Total liabilities"),
    _m("stockholders_equity", BAL, INST, CUR, ("StockholdersEquity",), False,
       "Equity attributable to the parent (excludes non-controlling interest)"),
    _m("goodwill", BAL, INST, CUR, ("Goodwill",), False, "Goodwill"),
    _m("intangibles", BAL, INST, CUR, ("IntangibleAssetsNetExcludingGoodwill",), False,
       "Intangible assets other than goodwill, net"),
    _m("inventory", BAL, INST, CUR, ("InventoryNet",), False, "Inventory, net"),
    _m("receivables", BAL, INST, CUR, ("AccountsReceivableNetCurrent",), False,
       "Accounts receivable, net, current"),
    _m("antidilutive_securities", INC, D, SH,
       ("AntidilutiveSecuritiesExcludedFromComputationOfEarningsPerShareAmount",), False,
       "Potentially dilutive securities excluded from diluted EPS"),
)})  # fmt: skip


@dataclass(frozen=True, slots=True)
class DerivedDefinition:
    name: str
    formula_id: str
    kind: ValueKind
    unit_kind: UnitKind
    additive: bool
    description: str


DERIVED: Mapping[str, DerivedDefinition] = MappingProxyType({d.name: d for d in (
    DerivedDefinition("free_cash_flow", "fcf-v1: operating_cash_flow - capex", D, CUR, True,
                      "Same filing, same period. Capex = PP&E purchases only (no intangibles, "
                      "no leases)."),
    DerivedDefinition("long_term_debt_total", "ltd-v1: long_term_debt, else noncurrent + current",
                      INST, CUR, False, "Both components required when LongTermDebt is absent"),
    DerivedDefinition("total_debt", "debt-v1: long_term_debt_total + short_term_borrowings", INST,
                      CUR, False, "Only when every component is reported in the same filing; "
                      "a missing component is never treated as zero"),
    DerivedDefinition("dilution_shares", "dil-v1: weighted_shares_diluted - weighted_shares_basic",
                      D, SH, False, "Incremental shares from dilutive securities"),
)})  # fmt: skip


def tag_index() -> Mapping[tuple[str, str], tuple[str, int]]:
    """(taxonomy, tag) -> (metric, priority) for every candidate tag."""
    out: dict[tuple[str, str], tuple[str, int]] = {}
    for m in METRICS.values():
        for i, key in enumerate(m.candidates):
            if key in out:
                raise ValueError(f"tag {key} mapped twice")
            out[key] = (m.name, i)
    return MappingProxyType(out)
