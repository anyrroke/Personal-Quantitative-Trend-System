"""SYNTHETIC TEST DATA for the Phase 6 valuation tests.

Every company, peer and history series here is artificial, deterministic and labelled
(source = SYNTHETIC-TEST-DATA). It is not real financial data, is used only inside tests and is
never written to any database. Real historical point-in-time valuation is NOT validated.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta

from pqp.core.enums import AssetType
from pqp.valuation.contract import (
    Datum,
    FinancialPeriod,
    MultipleObservation,
    ValuationInput,
    point_in_time,
)
from pqp.valuation.dcf import DCFAssumptions
from pqp.valuation.relative import Peer
from pqp.valuation.scenarios import Scenario

SRC = "SYNTHETIC-TEST-DATA"
AS_OF = datetime(2026, 11, 13, 22, 0, tzinfo=UTC)
FY = (date(2023, 12, 31), date(2024, 12, 31), date(2025, 12, 31))


def published(period_end: date) -> datetime:
    return datetime.combine(period_end + timedelta(days=45), datetime.min.time(), UTC) + (
        timedelta(hours=21))  # fmt: skip


def d(value: float | None, period_end: date | None = None, *, known: bool = True,
      published_ts: bool = True, quality: str = "VALID",
      at: datetime | None = None) -> Datum:  # fmt: skip
    pub = at if at is not None else (published(period_end) if period_end else None)
    return Datum(value, period_end, pub if published_ts else None,
                 (pub + timedelta(hours=1)) if (known and pub) else None, "v1", SRC,
                 (pub + timedelta(hours=1)) if pub else None, quality)  # fmt: skip


@dataclass(frozen=True)
class Co:
    """Three fiscal years of a synthetic company (oldest first) plus market data."""

    revenue: tuple[float, float, float] = (1000.0, 1100.0, 1210.0)
    op_margin: tuple[float, float, float] = (0.20, 0.20, 0.20)
    da_pct: float = 0.04
    capex_pct: float = 0.05
    ocf_pct: tuple[float, float, float] = (0.20, 0.20, 0.20)
    cash: float = 300.0
    debt: float = 200.0
    shares: tuple[float, float, float] = (100.0, 100.0, 100.0)
    diluted: tuple[float, float, float] = (102.0, 102.0, 102.0)
    tax_rate: float = 0.21
    book: float = 900.0
    forward_eps: float | None = None
    price: float = 40.0
    price_1y_ago: float | None = 36.0
    symbol: str = "ZZVAL"
    sector: str | None = "SOFTWARE"
    business_model: str | None = "SUBSCRIPTION"
    asset_type: AssetType = AssetType.STOCK
    history: tuple[MultipleObservation, ...] = field(default_factory=tuple)

    def period(self, i: int) -> FinancialPeriod:
        pe = FY[i]
        rev = self.revenue[i]
        ebit = rev * self.op_margin[i]
        ni = ebit * (1 - self.tax_rate) if ebit > 0 else ebit
        eps = ni / self.diluted[i]
        vals = {
            "revenue": d(rev, pe), "gross_profit": d(rev * 0.6, pe),
            "operating_income": d(ebit, pe), "ebit": d(ebit, pe),
            "depreciation_amortization": d(rev * self.da_pct, pe),
            "ebitda": d(ebit + rev * self.da_pct, pe), "net_income": d(ni, pe),
            "eps": d(ni / self.shares[i], pe), "eps_diluted": d(eps, pe),
            "operating_cash_flow": d(rev * self.ocf_pct[i], pe),
            "capex": d(rev * self.capex_pct, pe),
            "free_cash_flow": d(rev * self.ocf_pct[i] - rev * self.capex_pct, pe),
            "cash": d(self.cash, pe), "total_debt": d(self.debt, pe),
            "shares_outstanding": d(self.shares[i], pe),
            "diluted_shares": d(self.diluted[i], pe), "tax_rate": d(self.tax_rate, pe),
            "book_equity": d(self.book, pe), "working_capital": d(rev * 0.1, pe),
        }  # fmt: skip
        if self.forward_eps is not None and i == 2:
            vals["forward_eps"] = d(self.forward_eps, pe)
        return FinancialPeriod(pe, vals, f"FY{pe.year}")

    def market(self, as_of: datetime = AS_OF) -> dict[str, Datum]:
        m = {"price": d(self.price, as_of.date(), at=as_of - timedelta(hours=1))}
        if self.price_1y_ago is not None:
            m["price_1y_ago"] = d(self.price_1y_ago, as_of.date() - timedelta(days=365),
                                  at=as_of - timedelta(days=365))  # fmt: skip
        return m

    def input(self, as_of: datetime = AS_OF) -> ValuationInput:
        return ValuationInput(self.symbol, self.asset_type, "USD",
                              [self.period(i) for i in range(3)], self.market(as_of),
                              self.sector, self.business_model, self.history)  # fmt: skip

    def view(self, as_of: datetime = AS_OF, mode: str = "HISTORICAL"):  # type: ignore[no-untyped-def]
        return point_in_time(self.input(as_of), as_of, mode)


NORMAL = Co()
HIGH_GROWTH = Co(
    revenue=(1000.0, 1400.0, 1960.0),
    op_margin=(0.22, 0.25, 0.28),
    ocf_pct=(0.25, 0.28, 0.30),
    price=400.0,
    price_1y_ago=250.0,
)
LOW_GROWTH = Co(revenue=(1000.0, 1020.0, 1040.0), price=30.0, price_1y_ago=30.0)
NEGATIVE_FCF = Co(ocf_pct=(0.02, 0.02, 0.02), capex_pct=0.15)
LOSS_MAKING = Co(op_margin=(-0.10, -0.08, -0.05), ocf_pct=(0.0, 0.01, 0.02), price=25.0)
NET_CASH = Co(cash=2000.0, debt=0.0)
HIGH_DEBT = Co(debt=3000.0)
HIGH_DILUTION = Co(shares=(100.0, 110.0, 121.0), diluted=(110.0, 125.0, 145.0))


def assumptions(growth: float = 0.08, margin: float = 0.20, years: int = 5, wacc: float = 0.09,
                g: float = 0.025, da: float = 0.04, capex: float = 0.05,
                nwc: float = 0.10, tax: float | None = None) -> DCFAssumptions:  # fmt: skip
    return DCFAssumptions((growth,) * years, (margin,) * years, da, capex, nwc, wacc, g, tax)


def scenarios(base_growth: float = 0.08, base_margin: float = 0.20,
              exit_multiples: tuple[float, float, float] | None = None
              ) -> tuple[Scenario, Scenario, Scenario]:  # fmt: skip
    ex = exit_multiples
    return (
        Scenario("BEAR", assumptions(base_growth - 0.05, base_margin - 0.04, wacc=0.10, g=0.015),
                 ("ev_ebitda", ex[0]) if ex else None, ("growth stalls", "margin compression")),
        Scenario("BASE", assumptions(base_growth, base_margin), ("ev_ebitda", ex[1]) if ex
                 else None, ("execution",)),
        Scenario("BULL", assumptions(base_growth + 0.05, base_margin + 0.04, wacc=0.085,
                                     g=0.03), ("ev_ebitda", ex[2]) if ex else None,
                 ("competition",)),
    )  # fmt: skip


def peers(n: int = 4, ev_ebitda: float = 15.0, pe: float = 25.0, ps: float = 4.0,
          sector: str = "SOFTWARE", model: str = "SUBSCRIPTION",
          known_at: datetime | None = AS_OF - timedelta(days=1)) -> list[Peer]:  # fmt: skip
    return [Peer(f"ZZPEER{i}", sector, model, "USD",
                 {"ev_ebitda": ev_ebitda + i - n / 2, "pe": pe + i - n / 2, "ps": ps,
                  "ev_revenue": ps, "pb": 5.0, "ev_fcf": 30.0, "forward_pe": pe},
                 known_at) for i in range(n)]  # fmt: skip


def history(name: str, values: list[float], end: date = date(2026, 10, 31)) -> tuple[
        MultipleObservation, ...]:  # fmt: skip
    out = []
    for i, v in enumerate(values):
        day = end - timedelta(days=30 * (len(values) - 1 - i))
        out.append(
            MultipleObservation(
                name, v, day, datetime.combine(day, datetime.min.time(), UTC) + timedelta(hours=22)
            )
        )
    return tuple(out)


def with_market(co: Co, **kw: float | None) -> Co:
    return replace(co, **kw)  # type: ignore[arg-type]
