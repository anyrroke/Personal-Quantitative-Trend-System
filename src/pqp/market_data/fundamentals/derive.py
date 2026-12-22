"""Point-in-time derivations from standardized SEC versions (P2-1 / P2-3).

Everything is computed AS OF an instant from the versions public at that instant, so a later
restatement can never leak into an earlier evaluation. Formula ids are versioned:

* quarter-v1: Q1 as reported; Q2 = H1 - Q1; Q3 = 9M - H1; Q4 = FY - 9M (additive metrics
  only; components share the fiscal-year start). A reported quarter always wins.
* ttm-v1: sum of the latest four contiguous fiscal quarters (additive metrics only).
* ytd-v1: the latest cumulative value as reported (H1 / 9M / FY).
* fcf-v1, ltd-v1, debt-v1, dil-v1: see pqp.core.financial_metrics.DERIVED (components from
  the same filing and the same period; a missing component is never zero).

Lineage (R3): every available value carries `lineage`, one InputRef per standardized input
(std_key, fact_key, metric, period, value, publication, coefficient), such that
value == sum(coefficient * input.value) and published_at == max(input.published_at).
`inputs` (source ids) is kept for compatibility.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from pqp.core.financial_metrics import DERIVED, METRICS
from pqp.core.fiscal import PeriodKind, classify_duration
from pqp.market_data.fundamentals.normalize import DATASET, StandardFact
from pqp.market_data.pit.store import PitConflict, PitResult, PitValue, PointInTimeStore

Period = tuple[str, date | None, date]


@dataclass(frozen=True, slots=True)
class InputRef:
    """One standardized input of a derived value, enough to trace and recompute it."""

    std_key: str  # StandardFact.std_key (fund.standardized_facts.std_key)
    fact_key: str  # StandardFact.source_fact_key (fund.xbrl_facts.fact_key)
    metric: str
    period: Period
    value: Decimal
    published_at: datetime
    coefficient: int  # +1 / -1


def _ref(v: PitValue, coefficient: int) -> InputRef:
    std = v.payload
    assert isinstance(std, StandardFact) and v.value is not None
    return InputRef(std.std_key, std.source_fact_key, std.metric,
                    (std.kind.value, std.period_start, std.period_end), v.value, v.published_at,
                    coefficient)  # fmt: skip


def _negate(refs: Iterable[InputRef]) -> tuple[InputRef, ...]:
    return tuple(InputRef(r.std_key, r.fact_key, r.metric, r.period, r.value, r.published_at,
                          -r.coefficient) for r in refs)  # fmt: skip


def recompute(lineage: Iterable[InputRef]) -> Decimal:
    """sum(coefficient * value): the value a derivation must equal (R3 recomputability)."""
    return sum((r.coefficient * r.value for r in lineage), Decimal(0))


@dataclass(frozen=True, slots=True)
class DerivedValue:
    cik: str
    metric: str
    kind: str
    period_start: date | None
    period_end: date | None
    value: Decimal | None
    formula: str
    inputs: tuple[str, ...]  # source ids of the versions used
    published_at: datetime | None  # the latest input publication (when it became computable)
    reason: str | None = None  # why value is None
    conflicts: tuple[str, ...] = ()  # conflicting inputs that made the value unavailable
    lineage: tuple[InputRef, ...] = ()  # structured inputs (empty when unavailable)

    @property
    def available(self) -> bool:
        return self.value is not None


def _visible(
    store: PointInTimeStore, cik: str, metric: str, as_of: datetime, known_at: datetime | None
) -> dict[Period, PitResult]:
    out: dict[Period, PitResult] = {}
    for key in store.keys(DATASET, cik, metric):
        r = store.resolve(key, as_of, known_at)
        if r is not None:
            kind, start, end = key[3]
            assert isinstance(end, date) and (start is None or isinstance(start, date))
            out[(str(kind), start, end)] = r
    return out


def _latest(stamps: Iterable[datetime | None]) -> datetime | None:
    known = [s for s in stamps if s is not None]
    return max(known) if known else None


def _value(v: PitValue) -> Decimal:
    assert v.value is not None
    return v.value


def _blocked(cik: str, metric: str, kind: str, start: date | None, end: date | None,
             formula: str, conflicts: Iterable[PitConflict]) -> DerivedValue:  # fmt: skip
    found = tuple(c.describe() for c in conflicts)
    return DerivedValue(cik, metric, kind, start, end, None, formula, (), None,
                        f"input conflict: {'; '.join(found)}", found)  # fmt: skip


def quarters(
    store: PointInTimeStore,
    cik: str,
    metric: str,
    as_of: datetime,
    known_at: datetime | None = None,
) -> list[DerivedValue]:
    """Fiscal quarters known at `as_of` (with the knowledge of `known_at`): reported ones, plus
    ones derived from year-to-date values along each fiscal year (running cumulative). A derived
    span must itself be a quarter; a conflicting input makes that quarter unavailable and stops
    the chain (later quarters would depend on it) - no value is ever chosen among conflicts."""
    if not METRICS[metric].additive:
        raise ValueError(f"{metric} is not additive: quarters cannot be derived")
    vis = _visible(store, cik, metric, as_of, known_at)
    q_kind = PeriodKind.QUARTER.value
    reported = {(s, e): r for (k, s, e), r in vis.items() if k == q_kind and s}
    cum_kinds = (PeriodKind.HALF_YEAR.value, PeriodKind.NINE_MONTHS.value, PeriodKind.ANNUAL.value)
    cumulative = {
        (s, e): (k, r) for (k, s, e), r in vis.items() if s is not None and k in cum_kinds
    }
    out: dict[tuple[date, date], DerivedValue] = {}
    for (s, e), r in reported.items():
        if isinstance(r, PitConflict):
            out[(s, e)] = _blocked(cik, metric, q_kind, s, e, "reported", [r])
        else:
            out[(s, e)] = DerivedValue(cik, metric, q_kind, s, e, _value(r), "reported",
                                       (r.source_id,), r.published_at,
                                       lineage=(_ref(r, 1),))  # fmt: skip
    for fy_start in sorted({s for s, _ in cumulative}):
        ends = sorted({e for s, e in cumulative if s == fy_start}
                      | {e for s, e in reported if s >= fy_start})  # fmt: skip
        prev_end = fy_start - timedelta(days=1)
        prev_cum = Decimal(0)
        prev_src: tuple[str, ...] = ()
        prev_pub: list[datetime | None] = []
        prev_refs: tuple[InputRef, ...] = ()  # lineage of prev_cum (all +1)
        for end in ends:
            span = (prev_end + timedelta(days=1), end)
            if (fy_start, end) in cumulative:
                kind, cum = cumulative[(fy_start, end)]
                if classify_duration(*span) is not PeriodKind.QUARTER:
                    break
                formula = f"quarter-v1: {kind} - previous cumulative"
                if isinstance(cum, PitConflict):
                    out.setdefault(
                        span, _blocked(cik, metric, q_kind, span[0], end, formula, [cum])
                    )
                    break
                if span not in out:
                    out[span] = DerivedValue(
                        cik, metric, q_kind, span[0], end, _value(cum) - prev_cum, formula,
                        (cum.source_id, *prev_src), _latest([cum.published_at, *prev_pub]),
                        lineage=(_ref(cum, 1), *_negate(prev_refs)),
                    )  # fmt: skip
                prev_cum, prev_src, prev_pub = _value(cum), (cum.source_id,), [cum.published_at]
                prev_refs = (_ref(cum, 1),)
            elif span in reported:
                q = reported[span]
                if isinstance(q, PitConflict):
                    break  # the cumulative chain cannot continue through a conflict
                prev_cum += _value(q)
                prev_src = (*prev_src, q.source_id)
                prev_pub = [*prev_pub, q.published_at]
                prev_refs = (*prev_refs, _ref(q, 1))
            else:
                continue
            prev_end = end
    return sorted(out.values(), key=lambda d: d.period_end or date.min)


def ttm(
    store: PointInTimeStore,
    cik: str,
    metric: str,
    as_of: datetime,
    known_at: datetime | None = None,
) -> DerivedValue:
    """Sum of the latest four contiguous quarters known at `as_of` / `known_at`."""

    def none(reason: str, conflicts: tuple[str, ...] = ()) -> DerivedValue:
        return DerivedValue(cik, metric, "TTM", None, None, None, "ttm-v1", (), None, reason,
                            conflicts)  # fmt: skip

    if not METRICS[metric].additive:
        return none(f"{metric} is not additive")
    qs = quarters(store, cik, metric, as_of, known_at)
    if len(qs) < 4:
        return none(f"only {len(qs)} quarters known")
    last = qs[-4:]
    for a, b in pairwise(last):
        assert a.period_end is not None and b.period_start is not None
        if b.period_start != a.period_end + timedelta(days=1):
            return none(f"quarters not contiguous at {a.period_end}")
    blocked = tuple(c for q in last for c in q.conflicts)
    if blocked:
        return none(f"input conflict: {'; '.join(blocked)}", blocked)
    total = sum((q.value or Decimal(0) for q in last), Decimal(0))
    return DerivedValue(cik, metric, "TTM", last[0].period_start, last[-1].period_end, total,
                        "ttm-v1: sum of 4 contiguous quarters",
                        tuple(s for q in last for s in q.inputs),
                        _latest(q.published_at for q in last),
                        lineage=tuple(r for q in last for r in q.lineage))  # fmt: skip


def ytd(
    store: PointInTimeStore,
    cik: str,
    metric: str,
    as_of: datetime,
    known_at: datetime | None = None,
) -> DerivedValue | None:
    """Latest cumulative (H1 / 9M / FY) value as reported."""
    vis = _visible(store, cik, metric, as_of, known_at)
    kinds = (PeriodKind.HALF_YEAR.value, PeriodKind.NINE_MONTHS.value, PeriodKind.ANNUAL.value)
    cum = [(end, kind, start, r) for (kind, start, end), r in vis.items() if kind in kinds]
    if not cum:
        return None
    end, kind, start, r = max(cum, key=lambda c: c[0])
    if isinstance(r, PitConflict):
        return _blocked(cik, metric, kind, start, end, "ytd-v1: as reported", [r])
    return DerivedValue(cik, metric, kind, start, end, r.value, "ytd-v1: as reported",
                        (r.source_id,), r.published_at, lineage=(_ref(r, 1),))  # fmt: skip


def _accession(v: PitValue) -> str:
    return v.source_id.split("#", 1)[0]


def derived(
    store: PointInTimeStore,
    cik: str,
    name: str,
    period: Period,
    as_of: datetime,
    known_at: datetime | None = None,
) -> DerivedValue:
    """fcf / long_term_debt_total / total_debt / dilution_shares for one exact period. Any
    conflicting component makes the result unavailable and is named in `conflicts`."""
    d = DERIVED[name]
    kind, start, end = period

    def get(metric: str) -> PitResult | None:
        return store.resolve((DATASET, cik, metric, (kind, start, end)), as_of, known_at)

    def unavailable(reason: str) -> DerivedValue:
        return DerivedValue(cik, name, kind, start, end, None, d.formula_id, (), None, reason)

    def combine(parts: list[PitResult], coefficients: tuple[int, ...]) -> DerivedValue:
        conflicts = [p for p in parts if isinstance(p, PitConflict)]
        if conflicts:
            return _blocked(cik, name, kind, start, end, d.formula_id, conflicts)
        values = [p for p in parts if isinstance(p, PitValue)]
        filings = {_accession(p) for p in values}
        if len(filings) > 1:
            return unavailable(f"components from different filings {sorted(filings)}")
        lineage = tuple(_ref(p, c) for p, c in zip(values, coefficients, strict=True))
        return DerivedValue(cik, name, kind, start, end, recompute(lineage), d.formula_id,
                            tuple(p.source_id for p in values),
                            _latest(p.published_at for p in values), lineage=lineage)  # fmt: skip

    if name == "free_cash_flow":
        ocf, capex = get("operating_cash_flow"), get("capex")
        if ocf is None or capex is None:
            return unavailable("operating_cash_flow and capex both required")
        return combine([ocf, capex], (1, -1))
    if name in ("long_term_debt_total", "total_debt"):
        ltd = get("long_term_debt")
        parts: list[PitResult]
        if ltd is not None:
            parts = [ltd]
        else:
            nc, cur = get("long_term_debt_noncurrent"), get("long_term_debt_current")
            if nc is None or cur is None:
                return unavailable("long_term_debt, or noncurrent + current, required")
            parts = [nc, cur]
        if name == "long_term_debt_total":
            return combine(parts, (1,) * len(parts))
        stb = get("short_term_borrowings")
        if stb is None:
            return unavailable("short_term_borrowings not reported (never assumed zero)")
        return combine([*parts, stb], (1,) * (len(parts) + 1))
    if name == "dilution_shares":
        dil, basic = get("weighted_shares_diluted"), get("weighted_shares_basic")
        if dil is None or basic is None:
            return unavailable("diluted and basic weighted shares both required")
        return combine([dil, basic], (1, -1))
    raise ValueError(f"unknown derived metric {name}")
