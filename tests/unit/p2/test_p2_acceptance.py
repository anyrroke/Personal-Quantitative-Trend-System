"""P2 integration acceptance: R1 + R2 + R3 together (SYNTHETIC data, mock HTTP, no database).

Covers the revised test matrix items that need the whole chain or larger random samples:
R1-08 (1000 timeline sets), R1-09 (8 versions x 200 sampled orders), R1-14 (1000 random
(T, K) incl. derived values), data consistency store <-> 0005 repository, rate-limit holding
for a concurrent service batch, security boundaries, and coarse performance budgets.
"""

import asyncio
import itertools
import random
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from pqp.market_data.fundamentals import derive
from pqp.market_data.fundamentals.normalize import DATASET, StandardFact, standardize
from pqp.market_data.fundamentals.persistence import InMemoryFundRepository
from pqp.market_data.ingestion.pit_service import PitIngestionService
from pqp.market_data.pit.store import (
    FilingRank,
    PitConflict,
    PitValue,
    PitVersion,
    PointInTimeStore,
    PublicationBasis,
    assert_no_lookahead,
)
from pqp.market_data.providers.config import RateLimit
from pqp.market_data.providers.fred import FredProvider
from pqp.market_data.providers.sec_edgar import SecEdgarProvider
from pqp.market_data.resilience import RateLimiter
from tests.fakes.sec_fred import CIK_A, CIK_B, Router
from tests.unit.p2.helpers import FAKE_KEY, RETRIEVED, run, sec, settings

ROOT = Path(__file__).resolve().parents[3]
KEY = ("sec_fact", "0000999999", "revenue", ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30)))
T0 = datetime(2025, 11, 14, 22, tzinfo=UTC)


def version(val: int, src: str, pub_h: int, known_h: int, rank: int = 0) -> PitVersion:
    return PitVersion(*KEY, Decimal(val), T0 + timedelta(hours=pub_h),
                      T0 + timedelta(hours=known_h), src, rank=rank,
                      publication_basis=PublicationBasis.ACCEPTANCE_CONSERVATIVE)  # fmt: skip


def store_of(versions: list[PitVersion]) -> PointInTimeStore:
    s = PointInTimeStore()
    s.add_many(versions)
    return s


# ---- R1-08: 1000 random sets, conflicts included -----------------------------------------------


def test_timeline_property_on_1000_random_sets() -> None:
    rng = random.Random(20261121)
    conflict_segments = 0
    for _ in range(1000):
        n = rng.randint(1, 7)
        versions = [version(rng.choice([1, 2, 3]), rng.choice(["A#t", "B#t", "C#t"]),
                            rng.choice([0, 0, 5, 30, 400]), rng.choice([1, 50, 500, 900]),
                            rng.choice([0, 0, 1])) for _ in range(n)]  # fmt: skip
        s = store_of(versions)
        for k in (None, T0 + timedelta(hours=60), T0 + timedelta(hours=600)):
            segs = s.timeline(KEY, k)
            if not segs:
                continue
            assert segs[-1].valid_to is None
            for a, b in itertools.pairwise(segs):
                assert a.valid_to == b.valid_from and a.valid_from < b.valid_from
            conflict_segments += sum(isinstance(g.result, PitConflict) for g in segs)
            # a resolve inside each segment returns exactly that segment's result
            for seg in segs:
                r = s.resolve(KEY, seg.valid_from, k)
                assert r is not None and type(r) is type(seg.result)
                assert r.record_ids == seg.result.record_ids
    assert conflict_segments > 0  # the sample really exercised conflict groups


# ---- R1-09: more than 6 versions, 200 sampled orders ----------------------------------------


def snapshot(s: PointInTimeStore) -> Any:
    out: list[Any] = []
    for k in (None, T0 + timedelta(hours=10), T0 + timedelta(hours=100)):
        for a in (T0, T0 + timedelta(hours=6), T0 + timedelta(hours=40), T0 + timedelta(days=60)):
            r = s.resolve(KEY, a, k)
            out.append(None if r is None else (type(r).__name__, r.value, r.record_ids))
        out.append([(g.valid_from, g.valid_to, g.result.record_ids, g.superseded)
                    for g in s.timeline(KEY, k)])  # fmt: skip
        out.append([c.record_ids for c in s.conflicts(k)])
        out.append(s.fingerprint(k))
    return out


def test_order_independence_with_8_versions_200_orders() -> None:
    versions = [
        version(460, "A#t", 0, 1), version(460, "A#t", 0, 1), version(461, "A#t", 0, 80),
        version(470, "B#t", 30, 31, FilingRank.AMENDMENT),
        version(470, "C#t", 30, 35, FilingRank.AMENDMENT), version(471, "D#t", 30, 90),
        version(460, "A#t", 5, 20), version(480, "E#t", 400, 401),
    ]  # fmt: skip
    expected = snapshot(store_of(versions))
    rng = random.Random(7)
    seen = set()
    for _ in range(200):
        order = versions[:]
        rng.shuffle(order)
        seen.add(tuple(id(v) for v in order))
        assert snapshot(store_of(order)) == expected
    assert len(seen) > 190  # (nearly) all sampled orders distinct


# ---- R1-14: 1000 random (T, K) over the real chain, derived values included ---------------------


def ingested() -> tuple[PointInTimeStore, list[StandardFact]]:
    s, _ = sec()
    store = PointInTimeStore()
    report = run(PitIngestionService(store, sec=s).ingest_company(CIK_A))
    assert report.complete
    bundle = run(sec()[0].fetch_xbrl_company(CIK_A))
    return store, standardize(bundle.facts.records, bundle.fiscal_year_end).facts


def test_no_lookahead_on_1000_random_time_pairs() -> None:
    store, _ = ingested()
    keys = store.keys(DATASET, CIK_A)
    rng = random.Random(14)
    start, span = datetime(2024, 10, 1, tzinfo=UTC), 900 * 24
    checked = derived_checked = 0
    for _ in range(1000):
        t = start + timedelta(hours=rng.randint(0, span))
        k = rng.choice([None, t, t + timedelta(days=rng.randint(0, 400))])
        results = [r for key in rng.sample(keys, 5) if (r := store.resolve(key, t, k))]
        assert_no_lookahead(results, t, k)
        checked += len(results)
        fy = ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30))
        for d in (derive.ttm(store, CIK_A, "revenue", t, k),
                  derive.derived(store, CIK_A, "free_cash_flow", fy, t, k)):  # fmt: skip
            if d.available:
                assert d.published_at is not None and d.published_at <= t
                assert all(r.published_at <= t for r in d.lineage)
                derived_checked += 1
    assert checked > 1000 and derived_checked > 50


# ---- data consistency: store (R1) <-> 0005 repository (R3) --------------------------------------


def test_store_and_repository_describe_the_same_facts() -> None:
    store, std = ingested()
    s, _ = sec()
    bundle = run(s.fetch_xbrl_company(CIK_A))
    repo = InMemoryFundRepository()
    repo.ingest_company(bundle.facts.records, std, RETRIEVED)
    std_rows = {row.std_key: row for row in repo.standardized.values()}
    records = [r for key in store.keys(DATASET, CIK_A) for r in store.records(key)]
    assert len(records) == len(std_rows) == len(std)
    for rec in records:
        payload = rec.version.payload
        assert isinstance(payload, StandardFact)
        row = std_rows[payload.std_key]
        assert row.value == rec.value and row.metric == payload.metric
        source = repo.xbrl_facts[payload.source_fact_key]
        assert source.xbrl_fact_id == row.xbrl_fact_id
        assert source.accession_no == payload.accession_no
        # the store's adopted publication equals the repository's effective publication
        result = store.resolve(rec.logical_key[0], datetime(2030, 1, 1, tzinfo=UTC))
        if isinstance(result, PitValue) and rec.record_id in result.record_ids:
            assert result.published_at == repo.effective_publication(payload.accession_no,
                                                                     RETRIEVED)  # fmt: skip


# ---- provider behaviour: concurrent service batch under one shared limiter -----------------------


def test_concurrent_batch_respects_the_shared_rate_limit() -> None:
    clock = {"t": 0.0}
    grants: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        clock["t"] += seconds
        await asyncio.sleep(0)

    class Recording(RateLimiter):
        async def acquire(self) -> None:
            await super().acquire()
            grants.append(clock["t"])

    limiter = Recording([RateLimit(calls=4, per_seconds=1)], clock=lambda: clock["t"],
                        sleep=fake_sleep)  # fmt: skip
    router = Router()
    sec_src = SecEdgarProvider(settings(), transport=httpx.MockTransport(router),
                               rate_limiter=limiter, clock=lambda: RETRIEVED)  # fmt: skip
    store = PointInTimeStore()
    svc = PitIngestionService(store, sec=sec_src, concurrency=8)
    batch = run(svc.ingest_companies([CIK_A, CIK_B] * 5))
    assert batch.complete and len(grants) == len(router.requests) == 5 * (3 + 2)
    for a, b in zip(grants, grants[4:], strict=False):  # any 5 consecutive grants span >= 1 s
        assert b - a >= 1.0 - 1e-9


# ---- security boundaries ------------------------------------------------------------------------


def test_fred_key_never_appears_in_reports_or_errors() -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    router = Router(override=fail)
    src = FredProvider(settings(), transport=httpx.MockTransport(router), clock=lambda: RETRIEVED)
    report = run(PitIngestionService(PointInTimeStore(), fred=src).ingest_series("ZZGDP"))
    assert not report.complete and FAKE_KEY not in str(report.to_dict())
    assert router.requests and FAKE_KEY in str(router.requests[0].url)  # sent, never echoed


def test_new_modules_never_read_environment_or_dotenv() -> None:
    new = [ROOT / "src/pqp/market_data/ingestion/pit_service.py",
           ROOT / "src/pqp/market_data/ingestion/wiring.py",
           ROOT / "src/pqp/market_data/fundamentals/persistence.py",
           ROOT / "src/pqp/cli/pit_cli.py"]  # fmt: skip
    for path in new:
        text = path.read_text()
        assert "os.environ" not in text and "getenv" not in text and ".env" not in text, path


def test_sec_and_fred_stay_disabled_in_the_config_file() -> None:
    from pqp.market_data.providers.config import load_providers_config

    cfg = load_providers_config(ROOT / "config/providers.yaml")
    for code in ("sec_edgar", "fred"):
        assert not cfg.get(code).enabled and cfg.get(code).adapter is None


# ---- performance budgets (coarse; measured values are printed for the audit record) --------------


@pytest.mark.parametrize("n_keys", [2000])
def test_store_performance_budget(n_keys: int, capsys: pytest.CaptureFixture[str]) -> None:
    rng = random.Random(1)
    versions = []
    for i in range(n_keys):
        key = ("sec_fact", f"{i % 50:010d}", f"m{i % 40}", ("ANNUAL", None, date(2020, 1, 1)
                                                           + timedelta(days=i)))  # fmt: skip
        for j in range(5):  # original, restatements, a duplicate
            versions.append(PitVersion(*key, Decimal(rng.randint(1, 3)), T0 + timedelta(days=j),
                                       T0 + timedelta(days=j, hours=1), f"S{j % 3}#t",
                                       rank=j % 2))  # fmt: skip
    t0 = time.perf_counter()
    store = store_of(versions)
    t_add = time.perf_counter() - t0
    keys = store.keys()
    t0 = time.perf_counter()
    for key in keys:
        store.resolve(key, T0 + timedelta(days=3), T0 + timedelta(days=10))
    t_resolve = time.perf_counter() - t0
    t0 = time.perf_counter()
    store.fingerprint()
    t_fp = time.perf_counter() - t0
    with capsys.disabled():
        print(
            f"\n[perf] {len(versions)} versions add={t_add:.3f}s; {len(keys)} resolves="
            f"{t_resolve:.3f}s; fingerprint={t_fp:.3f}s"
        )
    assert t_add < 10 and t_resolve < 10 and t_fp < 10  # generous: catches pathologies only
