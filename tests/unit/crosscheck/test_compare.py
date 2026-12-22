"""Cross-source comparison and the source runner (2026-12-19). TEST DATA ONLY, no network."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from pqp.core.config import Settings
from pqp.core.errors import MissingCredentialsError
from pqp.market_data.crosscheck import (
    DailyObs,
    QuoteObs,
    SourceStatus,
    Verdict,
    compare_daily,
    compare_quotes,
    fetch_daily,
)
from pqp.market_data.crosscheck.sources import BY_NAME, SourceSpec, normalize_bar
from pqp.market_data.providers.errors import RateLimitedError

D1, D2 = date(2026, 12, 17), date(2026, 12, 18)


def bar(
    src: str,
    d: date,
    close: str,
    *,
    vol: str = "1000",
    adj: str = "split",
    basis: str = "consolidated",
) -> DailyObs:
    c = Decimal(close)
    return DailyObs(src, "AAPL", d, c, c, c, c, Decimal(vol), adj, basis)


def test_agree_within_tolerance() -> None:
    [c] = compare_daily([bar("a", D1, "100.00"), bar("b", D1, "100.20"), bar("c", D1, "99.90")])
    assert c.verdict is Verdict.AGREE and c.consensus_close == Decimal("100.00")
    assert c.outliers == () and c.max_dev_bps["b"] == 20.0


def test_outlier_flagged_and_split_note() -> None:
    [c] = compare_daily(
        [bar("a", D1, "100"), bar("b", D1, "100.1"), bar("av", D1, "400", adj="raw")]
    )
    assert c.verdict is Verdict.DISAGREE and c.outliers == ("av",)
    assert "adjustment basis differs" in c.note


def test_missing_day_and_single_source() -> None:
    checks = compare_daily([bar("a", D1, "1"), bar("b", D1, "1"), bar("a", D2, "1")])
    d2 = next(c for c in checks if c.session_date == D2)
    assert d2.verdict is Verdict.SINGLE_SOURCE and d2.missing == ("b",)


def test_volume_only_among_consolidated_feeds() -> None:
    [c] = compare_daily(
        [
            bar("a", D1, "1", vol="1000"),
            bar("b", D1, "1", vol="1010"),
            bar("alp", D1, "1", vol="30", basis="iex"),
            bar("x", D1, "1", vol="2000"),
        ]
    )
    assert c.volume_outliers == ("x",)


def test_quotes_median_and_age_gap() -> None:
    t0 = datetime(2026, 12, 18, 20, tzinfo=UTC)
    t1 = datetime(2026, 12, 18, 20, 15, tzinfo=UTC)
    [c] = compare_quotes(
        [
            QuoteObs("a", "AAPL", Decimal("100"), t0, True),
            QuoteObs("b", "AAPL", Decimal("100.5"), t1, False),
            QuoteObs("c", "AAPL", Decimal("110"), t1, False),
        ]
    )
    assert c.verdict is Verdict.DISAGREE and c.outliers == ("c",) and c.max_age_gap_s == 900


def test_normalize_massive_start_to_ny_date() -> None:
    class Agg:
        start = datetime(2026, 12, 18, 5, tzinfo=UTC)
        open = high = low = close = Decimal("1")
        volume = Decimal("5")

    o = normalize_bar(BY_NAME["massive"], "AAPL", Agg())
    assert o.session_date == D2 and o.adjustment == "split"


def test_runner_isolates_failing_and_keyless_sources() -> None:
    class Good:
        async def daily_bars(self, s: str, a: date, b: date) -> list[dict[str, Any]]:
            return [
                {"session_date": D1, "close": Decimal("1"), "adjustment": "split"},
                {"session_date": date(2026, 1, 1), "close": Decimal("1")},
            ]  # out of range

    class NoKey:
        async def daily_bars(self, s: str, a: date, b: date) -> list[Any]:
            raise MissingCredentialsError("X", ["X_KEY"])

    class Limited:
        async def daily_bars(self, s: str, a: date, b: date) -> list[Any]:
            raise RateLimitedError("y", "HTTP 429")

    impl = {"tradier": Good(), "twelvedata": NoKey(), "alpaca": Limited()}

    def factory(spec: SourceSpec, settings: Settings) -> Any:
        return impl[spec.name]

    res = asyncio.run(
        fetch_daily(
            Settings(_env_file=None),
            ["AAPL"],
            D1,
            D2,  # type: ignore[call-arg]
            ["tradier", "twelvedata", "alpaca", "finnhub"],
            factory,
        )
    )
    st = {r.source: r.status for r in res}
    assert st == {
        "tradier": SourceStatus.OK,
        "twelvedata": SourceStatus.NO_KEY,
        "alpaca": SourceStatus.ERROR,
        "finnhub": SourceStatus.NOT_SUPPORTED,
    }
    good = next(r for r in res if r.source == "tradier")
    assert len(good.daily) == 1 and good.daily[0].session_date == D1
