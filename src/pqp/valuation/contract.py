"""Valuation data contract and point-in-time view (Phase 6).

Every input value is a `Datum` carrying its own time and source metadata (observation_date,
published_at, known_at, vintage, source, received_at, data quality). `point_in_time()` builds
the view a valuation at `as_of` may use:

* a datum whose `known_at` or `published_at` is after `as_of` is EXCLUDED (future data);
* `known_at <= as_of` proves the datum was available (PIT COMPLETE);
* only `published_at <= as_of` (known_at missing) -> usable, PIT INCOMPLETE;
* no timestamp at all -> cannot be proven public: EXCLUDED in HISTORICAL mode, usable but
  PIT UNPROVEN in CURRENT mode (a live valuation of today's data);
* quality INVALID -> excluded; SUSPECT -> used and flagged.

Derived values (net debt, EV, margins, growth...) are computed only from usable components; a
missing component is never treated as zero. Real historical PIT validation has NOT been
performed (E-19: macro vintage semantics incomplete; fixtures are synthetic).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import MappingProxyType

from pqp.core.asset_profiles import profile_for
from pqp.core.enums import AssetType
from pqp.valuation.params import MAX_FINANCIAL_AGE_DAYS, MAX_PRICE_AGE_DAYS
from pqp.valuation.types import PitStatus, check_finite, finite

REAL_PIT_VALIDATION = "NOT_PERFORMED (E-19 open; synthetic fixtures only)"
FINANCIAL_FIELDS = (
    "revenue", "gross_profit", "operating_income", "ebit", "ebitda", "net_income", "eps",
    "eps_diluted", "forward_eps", "free_cash_flow", "operating_cash_flow", "capex",
    "depreciation_amortization", "cash", "total_debt", "shares_outstanding", "diluted_shares",
    "working_capital", "tax_rate", "book_equity",
)  # fmt: skip
MARKET_FIELDS = ("price", "price_1y_ago", "market_cap", "enterprise_value", "shares_outstanding")
QUALITY = frozenset({"VALID", "SUSPECT", "INVALID", "UNCHECKED"})


@dataclass(frozen=True, slots=True)
class Datum:
    value: float | None
    observation_date: date | None = None  # period end / price date
    published_at: datetime | None = None
    known_at: datetime | None = None  # first time this system could know the value
    vintage: str | None = None
    source: str = "UNKNOWN"
    received_at: datetime | None = None
    quality: str = "UNCHECKED"  # VALID / SUSPECT / INVALID / UNCHECKED

    def __post_init__(self) -> None:
        if self.value is not None:
            check_finite("Datum.value", self.value)  # NaN / +-Infinity rejected, never zeroed
            # R6-05: stored as a float, so products overflow to inf (caught) - never to a huge int
            object.__setattr__(self, "value", float(self.value))
        if self.observation_date is not None and not _plain_date(self.observation_date):
            raise ValueError("Datum.observation_date must be a datetime.date, not a datetime")
        if self.quality not in QUALITY:
            raise ValueError(f"unknown data quality status {self.quality!r}")
        for ts in (self.published_at, self.known_at, self.received_at):
            if ts is not None and not _aware(ts):
                raise ValueError("timestamps must be timezone-aware")


def _plain_date(d: object) -> bool:
    """R6-06: a calendar date (datetime is a date subclass and would fail comparisons)."""
    return isinstance(d, date) and not isinstance(d, datetime)


def _aware(ts: object) -> bool:
    return isinstance(ts, datetime) and ts.utcoffset() is not None


@dataclass(frozen=True, slots=True)
class FinancialPeriod:
    period_end: date
    values: Mapping[str, Datum]
    label: str = ""  # e.g. "FY2025", "TTM 2026Q3"; periods must be the same kind (annual / TTM)

    def __post_init__(self) -> None:
        if not _plain_date(self.period_end):
            raise ValueError("FinancialPeriod.period_end must be a datetime.date")  # R6-06


@dataclass(frozen=True, slots=True)
class MultipleObservation:
    name: str  # e.g. "pe", "ps", "ev_ebitda"
    value: float | None
    observation_date: date
    known_at: datetime | None

    def __post_init__(self) -> None:
        if self.value is not None:
            check_finite("MultipleObservation.value", self.value)
            object.__setattr__(self, "value", float(self.value))  # R6-05
        if not _plain_date(self.observation_date):
            raise ValueError("MultipleObservation.observation_date must be a datetime.date")
        if self.known_at is not None and not _aware(self.known_at):
            raise ValueError("MultipleObservation.known_at must be timezone-aware")  # R6-06


@dataclass(frozen=True, slots=True)
class ValuationInput:
    symbol: str
    asset_type: AssetType
    currency: str
    periods: Sequence[FinancialPeriod]
    market: Mapping[str, Datum]
    sector: str | None = None
    business_model: str | None = None
    multiple_history: Sequence[MultipleObservation] = ()


@dataclass(frozen=True, slots=True)
class Exclusion:
    field: str
    reason: str  # FUTURE / NO_TIMESTAMP / INVALID_QUALITY / NULL_VALUE


@dataclass(frozen=True, slots=True)
class PitView:
    symbol: str
    as_of: datetime
    mode: str  # HISTORICAL / CURRENT
    applicable: bool  # issuer has company financial statements (not an index / ETF)
    currency: str
    sector: str | None
    business_model: str | None
    current: Mapping[str, Datum]
    previous: Mapping[str, Datum]
    older: Mapping[str, Datum]  # about two years before current (growth deceleration)
    market: Mapping[str, Datum]
    current_period: str | None
    previous_period: str | None
    multiple_history: tuple[MultipleObservation, ...]
    excluded: tuple[Exclusion, ...]
    pit_status: PitStatus
    flags: tuple[str, ...]
    real_pit_validation: str = REAL_PIT_VALIDATION

    # ---- raw access (None when missing; never zero-filled) ----
    def cur(self, name: str) -> float | None:
        d = self.current.get(name)
        return d.value if d is not None else None

    def prev(self, name: str) -> float | None:
        d = self.previous.get(name)
        return d.value if d is not None else None

    def mkt(self, name: str) -> float | None:
        d = self.market.get(name)
        return d.value if d is not None else None

    # ---- derived (each returns None unless every component is usable) ----
    def ebit(self) -> float | None:
        v = self.cur("ebit")
        return v if v is not None else self.cur("operating_income")

    def ebitda(self) -> float | None:
        v = self.cur("ebitda")
        if v is not None:
            return v
        e, da = self.ebit(), self.cur("depreciation_amortization")
        return e + da if e is not None and da is not None else None

    def fcf(self, previous: bool = False) -> float | None:
        get = self.prev if previous else self.cur
        v = get("free_cash_flow")
        if v is not None:
            return v
        ocf, capex = get("operating_cash_flow"), get("capex")
        return ocf - abs(capex) if ocf is not None and capex is not None else None

    def eps(self) -> float | None:
        v = self.cur("eps_diluted")
        return v if v is not None else self.cur("eps")

    def diluted_shares(self) -> float | None:
        v = self.cur("diluted_shares")
        return v if v is not None else self.cur("shares_outstanding")

    def net_debt(self) -> float | None:
        debt, cash = self.cur("total_debt"), self.cur("cash")
        return debt - cash if debt is not None and cash is not None else None

    def market_cap(self) -> float | None:
        v = self.mkt("market_cap")
        if v is not None:
            return v
        price = self.mkt("price")
        shares = self.mkt("shares_outstanding") or self.cur("shares_outstanding")
        return price * shares if price is not None and shares is not None else None

    def enterprise_value(self) -> float | None:
        v = self.mkt("enterprise_value")
        if v is not None:
            return v
        mc, nd = self.market_cap(), self.net_debt()
        return mc + nd if mc is not None and nd is not None else None

    def margin(self, numerator: str, previous: bool = False) -> float | None:
        """numerator: "operating" (EBIT, else operating income) or a field name."""
        get = self.prev if previous else self.cur
        if numerator == "operating":
            num = get("ebit")
            num = num if num is not None else get("operating_income")
        else:
            num = get(numerator)
        rev = get("revenue")
        return num / rev if num is not None and rev is not None and rev > 0 else None

    def growth(self, name: str) -> float | None:
        now, before = self.cur(name), self.prev(name)
        if now is None or before is None or before <= 0:
            return None
        return now / before - 1

    def growth_previous(self, name: str) -> float | None:
        d_now, d_before = self.previous.get(name), self.older.get(name)
        now = d_now.value if d_now is not None else None
        before = d_before.value if d_before is not None else None
        if now is None or before is None or before <= 0:
            return None
        return now / before - 1

    def dilution(self) -> float | None:
        dil, basic = self.cur("diluted_shares"), self.cur("shares_outstanding")
        return dil / basic - 1 if dil is not None and basic is not None and basic > 0 else None

    def share_growth(self) -> float | None:
        # R6-08: like with like - diluted with diluted, else basic with basic, never mixed
        for name in ("diluted_shares", "shares_outstanding"):
            now, before = self.cur(name), self.prev(name)
            if now is not None and before is not None:
                return now / before - 1 if before > 0 else None
        return None


def _proof(d: Datum, as_of: datetime, mode: str) -> tuple[str | None, str | None]:
    """(proof, exclusion reason). proof: KNOWN / PUBLISHED / UNPROVEN."""
    if d.value is None:
        return None, "NULL_VALUE"
    if not finite(d.value):  # defensive: Datum already refuses non-finite values
        return None, "NON_FINITE"
    if d.quality == "INVALID":
        return None, "INVALID_QUALITY"
    if (d.known_at is not None and d.known_at > as_of) or (
            d.published_at is not None and d.published_at > as_of):  # fmt: skip
        return None, "FUTURE"
    if d.observation_date is not None and d.observation_date > as_of.date():
        # a value describing a date after as_of is future data whatever its other timestamps
        # say (checked per Datum, not only through FinancialPeriod.period_end)
        return None, "FUTURE"
    if d.known_at is not None:
        return "KNOWN", None
    if d.published_at is not None:
        return "PUBLISHED", None
    return ("UNPROVEN", None) if mode == "CURRENT" else (None, "NO_TIMESTAMP")


def point_in_time(inp: ValuationInput, as_of: datetime, mode: str = "HISTORICAL") -> PitView:
    if as_of.utcoffset() is None:
        raise ValueError("as_of must be timezone-aware")
    if mode not in ("HISTORICAL", "CURRENT"):
        raise ValueError("mode must be HISTORICAL or CURRENT")
    excluded: list[Exclusion] = []
    proofs: list[str] = []
    flags: list[str] = []

    def filt(values: Mapping[str, Datum], prefix: str) -> dict[str, Datum]:
        out: dict[str, Datum] = {}
        for name, d in values.items():
            proof, why = _proof(d, as_of, mode)
            if proof is None:
                excluded.append(Exclusion(f"{prefix}{name}", why or "UNKNOWN"))
                continue
            out[name] = d
            proofs.append(proof)
            if d.quality == "SUSPECT":
                flags.append(f"SUSPECT_DATA:{prefix}{name}")
        return out

    # periods: keep those with a usable revenue; latest = current, ~1 year earlier = previous
    usable: list[tuple[FinancialPeriod, dict[str, Datum]]] = []
    for p in sorted(inp.periods, key=lambda x: x.period_end, reverse=True):
        if p.period_end > as_of.date():
            excluded.append(Exclusion(f"period:{p.label or p.period_end}", "FUTURE"))
            continue
        usable.append((p, {k: v for k, v in p.values.items()}))
    cur_p = next(((p, v) for p, v in usable if _proof(v.get("revenue", Datum(None)), as_of,
                                                    mode)[0] is not None), None)  # fmt: skip
    current: dict[str, Datum] = {}
    previous: dict[str, Datum] = {}
    older: dict[str, Datum] = {}
    prev_label = cur_label = None
    if cur_p is not None:
        current = filt(cur_p[1], "")
        cur_label = cur_p[0].label or cur_p[0].period_end.isoformat()
        cutoff = cur_p[0].period_end - timedelta(days=300)
        prev_p = next(((p, v) for p, v in usable if p.period_end <= cutoff), None)
        if prev_p is not None:
            previous = filt(prev_p[1], "previous:")
            prev_label = prev_p[0].label or prev_p[0].period_end.isoformat()
            cutoff2 = prev_p[0].period_end - timedelta(days=300)
            old_p = next(((p, v) for p, v in usable if p.period_end <= cutoff2), None)
            if old_p is not None:
                older = filt(old_p[1], "older:")
        if (as_of.date() - cur_p[0].period_end).days > MAX_FINANCIAL_AGE_DAYS:
            flags.append("STALE_FINANCIALS")
    else:
        flags.append("NO_USABLE_FINANCIAL_PERIOD")
    market = filt(inp.market, "market:")
    price = market.get("price")
    if price is not None and price.observation_date is not None and (
            as_of.date() - price.observation_date).days > MAX_PRICE_AGE_DAYS:  # fmt: skip
        flags.append("STALE_PRICE")
    history: list[MultipleObservation] = []
    for h in inp.multiple_history:
        if h.value is None or not finite(h.value) or h.observation_date > as_of.date():
            continue
        if h.known_at is not None and h.known_at > as_of:
            continue
        if h.known_at is None:
            if mode == "HISTORICAL":
                continue
            flags.append("HISTORY_KNOWN_AT_MISSING")
        history.append(h)
    if "UNPROVEN" in proofs:
        status = PitStatus.UNPROVEN
    elif "PUBLISHED" in proofs:
        status = PitStatus.INCOMPLETE
    else:
        status = PitStatus.COMPLETE
    applicable = profile_for(inp.asset_type).has_financial_statements
    if not applicable:
        flags.append(f"NO_COMPANY_FINANCIALS:{inp.asset_type.value}")
    return PitView(inp.symbol, as_of, mode, applicable, inp.currency, inp.sector,
                   inp.business_model, MappingProxyType(current), MappingProxyType(previous),
                   MappingProxyType(older), MappingProxyType(market), cur_label, prev_label,
                   tuple(history), tuple(excluded), status,
                   tuple(dict.fromkeys(flags)))  # fmt: skip


def datum_from_pit(pit: object, observation_date: date | None = None,
                   quality: str = "UNCHECKED") -> Datum:  # fmt: skip
    """Adapt a P2 `PitValue` (pqp.market_data.pit.store; duck-typed so this package never imports
    market_data) to a Datum, keeping published_at / vintage / source.

    known_at = the system knowledge time of the observation (`version.retrieved_at`). Note that
    `PitValue.known_at` is the QUERY's knowledge cutoff (None for a default query), not the
    time the fact became known, so it is not used. A P2 conflict (no single value) is refused."""
    version = getattr(pit, "version", None)
    if version is None or not hasattr(pit, "value") or hasattr(pit, "candidates"):
        raise ValueError("not a resolved PitValue (conflicts must be resolved by the caller)")
    value = getattr(pit, "value", None)
    sources = getattr(pit, "sources", ()) or ("UNKNOWN",)
    vintage = getattr(pit, "vintage_date", None)
    knowledge = getattr(version, "retrieved_at", None)
    return Datum(
        None if value is None else float(value),
        observation_date,
        getattr(pit, "published_at", None),
        knowledge,
        vintage.isoformat() if isinstance(vintage, date) else None,
        str(sources[0]),
        knowledge,
        quality,
    )
