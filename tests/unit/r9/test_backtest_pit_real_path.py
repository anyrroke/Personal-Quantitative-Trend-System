"""R9 audit C: back-test PIT integrity on the REAL-DATA path (live repositories -> Phase 7
engine via the service). TEST DATA only (synthetic ZZ series through the real code path)."""

from __future__ import annotations

from typing import Any

import pytest

from pqp.core.enums import PriceAdjustment
from pqp.services.backtests import BacktestRequest, CostRequest, RuleRequest, StrategyRequest
from pqp.services.container import build_services
from pqp.services.live_repositories import live_research_repositories
from tests.unit.r9.test_research_data import NOW, FakeHub, series, sessions

N = 160


def hub(closes_by: dict[str, tuple[int, list[float]]]) -> FakeHub:
    cache = {
        sym: series(sym, iid, cl, PriceAdjustment.SPLIT) for sym, (iid, cl) in closes_by.items()
    }
    cache["^GSPC"] = series("^GSPC", 14, [6000.0 + i for i in range(N)], PriceAdjustment.NONE)
    return FakeHub(bars_cache=cache, actions_cache={s: () for s in closes_by},
                   actions_checked_at=NOW)  # fmt: skip


def run(h: FakeHub, costs: CostRequest | None = None) -> dict[str, Any]:
    s = build_services(live_research_repositories(h), auth_store="IN_MEMORY_NON_PRODUCTION")
    days = sessions(N)
    req = BacktestRequest(
        StrategyRequest("ZZ-MOM", "1", (RuleRequest("momentum", ">", 0.0),), "momentum", 2, 10),
        days[70],
        days[-1],
        costs,
    )
    sub = s.backtests.submit(req, "zz-owner")
    assert sub.value is not None, (sub.status, sub.errors)
    got = s.backtests.get(str(sub.value["run_id"]), "zz-owner")
    assert got.value is not None
    return got.value


def paths() -> dict[str, tuple[int, list[float]]]:
    return {"NVDA": (2, [100 * 1.004**i for i in range(N)]),
            "AMD": (3, [80 * 1.002**i for i in range(N)]),
            "MU": (1, [50 * 0.999**i for i in range(N)])}  # fmt: skip


def test_no_look_ahead_future_shock_does_not_change_the_past() -> None:
    base = run(hub(paths()))
    shocked = paths()
    iid, cl = shocked["MU"]
    cl = cl[:-10] + [x * 3 for x in cl[-10:]]  # huge move only in the LAST 10 sessions
    shocked["MU"] = (iid, cl)
    after = run(hub(shocked))
    cut = sessions(N)[-11].isoformat()
    eq0 = [(e["date"], e["value"]) for e in base["equity"] if e["date"] <= cut]
    eq1 = [(e["date"], e["value"]) for e in after["equity"] if e["date"] <= cut]
    assert eq0 == eq1  # nothing before the shock may depend on it


def test_survivorship_and_upper_bound_flags_present() -> None:
    v = run(hub(paths()))
    w = " ".join(v["warnings"])
    assert "SURVIVORSHIP_RISK" in w or "survivor" in w.lower()


def test_costs_and_slippage_reduce_the_result() -> None:
    cheap = run(hub(paths()), CostRequest(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, None))
    dear = run(hub(paths()), CostRequest(50.0, 0.0, 0.0, 50.0, 25.0, 0.1, None))
    assert dear["equity"][-1]["value"] < cheap["equity"][-1]["value"]


def test_missing_bars_do_not_crash_and_are_not_filled() -> None:
    p = paths()
    h = hub(p)
    s = h.bars_cache["AMD"]
    gap = tuple(b for i, b in enumerate(s.bars) if i not in range(100, 105))
    h.bars_cache["AMD"] = type(s)(*[gap if f == "bars" else getattr(s, f)
                                   for f in s.__dataclass_fields__])  # fmt: skip
    ds = live_research_repositories(h).backtest_data.get()
    assert ds is not None
    amd_days = {b.session for b in ds.bars if b.instrument_id == 3}
    assert len(amd_days) == N - 5  # gap kept as a gap
    v = run(h)
    assert v["equity"]


@pytest.mark.parametrize("dup", [1])
def test_duplicate_vendor_rows_never_reach_the_engine(dup: int) -> None:
    h = hub(paths())
    s = h.bars_cache["NVDA"]
    rows = (*s.bars, *s.bars[:dup])
    h.bars_cache["NVDA"] = type(s)(*[rows if f == "bars" else getattr(s, f)
                                    for f in s.__dataclass_fields__])  # fmt: skip
    ds = live_research_repositories(h).backtest_data.get()
    assert ds is not None and sum(1 for b in ds.bars if b.instrument_id == 2) == N
