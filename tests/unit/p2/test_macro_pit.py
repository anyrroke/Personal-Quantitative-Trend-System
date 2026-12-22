"""P2-2/3/4: FRED vintages, revisions, units and the macro catalog (SYNTHETIC data)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from pqp.market_data.macro.normalize import load_catalog, to_versions, unit_scale
from pqp.market_data.pit.query import PitQuery
from pqp.market_data.pit.store import PointInTimeStore, assert_no_lookahead
from pqp.market_data.providers.base import MacroRequest
from tests.unit.p2.helpers import fred, run

ROOT = Path(__file__).resolve().parents[3]
VERIFIED = ["FEDFUNDS", "DGS2", "DGS10", "T10Y2Y", "CPIAUCSL", "CPILFESL", "PCEPI", "PCEPILFE",
            "UNRATE", "PAYEMS", "ICSA", "GDP", "GDPC1", "INDPRO", "UMCSENT"]  # fmt: skip
# R9 (2026-12-19): regime / liquidity inputs, fetched with the real FRED API (api_verified)
R9_API_VERIFIED = ["VIXCLS", "DTWEXBGS", "BAMLH0A0HYM2", "WALCL", "M2SL"]
R9_EVIDENCE = "docs/audits/phase-r9-local-research-terminal/evidence/real-api/fred_regime_series.txt"


def t(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


def load(series: str) -> tuple[PitQuery, list[str]]:
    p, _ = fred()
    info, _ = run(p.fetch_series_info(series))
    rows = run(p.fetch_vintages(MacroRequest(source_series_id=series, vintages=True))).records
    versions, issues = to_versions(rows, info)
    store = PointInTimeStore()
    store.add_many(versions)
    return PitQuery(store), issues


def test_vintage_restore_by_date() -> None:
    q, _ = load("ZZGDP")
    obs = date(2025, 4, 1)

    def value_at(as_of: datetime) -> Decimal | None:
        return {d: v for d, v, _ in q.macro("ZZGDP", as_of)}.get(obs)

    assert value_at(t(2025, 7, 30, 12)) is None  # advance estimate not public until day end
    assert value_at(t(2025, 8, 1)) == Decimal("100.0") * 1_000_000_000
    assert value_at(t(2025, 9, 1)) == Decimal("101.0") * 1_000_000_000
    assert value_at(t(2025, 10, 1)) == Decimal("102.0") * 1_000_000_000
    assert date(2025, 7, 1) not in {d for d, _, _ in q.macro("ZZGDP", t(2025, 10, 30, 12))}


def test_revisions_do_not_change_an_earlier_evaluation() -> None:
    p, _ = fred()
    info, _ = run(p.fetch_series_info("ZZGDP"))
    rows = run(p.fetch_vintages(MacroRequest(source_series_id="ZZGDP", vintages=True))).records
    first_vintage = [r for r in rows if r.realtime_start == date(2025, 7, 30)]
    early = PointInTimeStore()
    early.add_many(to_versions(first_vintage, info)[0])
    full = PointInTimeStore()
    full.add_many(to_versions(rows, info)[0])
    as_of = t(2025, 8, 15)
    assert PitQuery(early).macro("ZZGDP", as_of) == PitQuery(full).macro("ZZGDP", as_of)
    history = PitQuery(full).history(("fred_obs", "ZZGDP", "value", (date(2025, 4, 1),)))
    assert [h.version.vintage_date for h in history] == [date(2025, 7, 30), date(2025, 8, 28),
                                                         date(2025, 9, 25)]  # fmt: skip
    assert history[0].valid_to == history[1].valid_from


def test_units_scaling_and_missing_values() -> None:
    q, issues = load("ZZPAY")
    [(_, value, version)] = q.macro("ZZPAY", t(2026, 1, 1))
    assert value == Decimal(160_000_000) and version.payload.raw_value == "160000"
    assert version.payload.scale == 1000 and version.payload.base_unit == "Persons"
    assert not issues
    rate, _ = load("ZZRATE")
    vals = {d: v for d, v, _ in rate.macro("ZZRATE", t(2026, 1, 1))}
    assert vals[date(2025, 7, 4)] is None and vals[date(2025, 7, 1)] == Decimal("4.5")
    assert unit_scale("Index 2017=100").recognised and not unit_scale("Furlongs").recognised


def test_frequencies_and_seasonal_flags() -> None:
    for sid, freq, sa in (("ZZGDP", "Q", "SAAR"), ("ZZPAY", "M", "SA"), ("ZZRATE", "D", "NSA")):
        q, _ = load(sid)
        _, _, version = q.macro(sid, t(2026, 1, 1))[0]
        assert (version.payload.frequency, version.payload.seasonal_adjustment) == (freq, sa)


def test_no_lookahead_for_macro() -> None:
    q, _ = load("ZZGDP")
    for month in range(6, 13):
        as_of = t(2025, month, 15)
        assert_no_lookahead([v for _, _, v in q.macro("ZZGDP", as_of)], as_of)


def test_metadata_missing_is_flagged() -> None:
    p, _ = fred()
    rows = run(p.fetch_vintages(MacroRequest(source_series_id="ZZPAY"))).records
    versions, issues = to_versions(rows, None)
    assert versions[0].value == Decimal(160000) and any("metadata missing" in i for i in issues)


def test_catalog_lists_only_verified_series() -> None:
    catalog = load_catalog(ROOT / "config" / "macro_series.yaml")
    assert [c.series_id for c in catalog] == VERIFIED + R9_API_VERIFIED
    by_id = {c.series_id: c.verification for c in catalog}
    assert {by_id[s] for s in VERIFIED} == {"documentation"}  # P2 entries: page checked
    assert {by_id[s] for s in R9_API_VERIFIED} == {"api_verified"}
    evidence = (ROOT / "docs/audits/p2-sec-fred/evidence/source-verification.md").read_text()
    assert all(f"| {sid} |" in evidence for sid in VERIFIED)
    r9 = (ROOT / R9_EVIDENCE).read_text()  # each R9 series has a real FRED row on record
    assert all(f"{sid} |" in r9 and f"{sid} ERROR" not in r9 for sid in R9_API_VERIFIED)
