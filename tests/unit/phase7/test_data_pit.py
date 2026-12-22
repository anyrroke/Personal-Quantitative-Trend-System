"""Phase 7 point-in-time data contract, revisions and survivorship metadata (SYNTHETIC DATA)."""

import math
from dataclasses import replace
from datetime import date, timedelta

import pytest

from pqp.backtest.data import (
    Bar,
    CorporateAction,
    Dataset,
    Instrument,
    Membership,
    SignalPoint,
    Universe,
    survivorship_assessment,
)
from pqp.backtest.types import MARKET, Trust
from tests.unit.phase7.fixtures import SRC, close_ts, instrument, sessions, world

DAYS = sessions()


def ds(signals: list[SignalPoint]) -> Dataset:
    return Dataset(
        "NYSE",
        [],
        [instrument(1)],
        Universe("U", (Membership(1, date(2000, 1, 1)),), True, SRC),
        signals,
    )


def sp(value: float, obs: date, known: object = "close", pub: object = None, vintage: str = "v1",
       trust: Trust = Trust.VERIFIED, inst: int = 1, source: str = SRC) -> SignalPoint:  # fmt: skip
    k = close_ts(obs) if known == "close" else known
    return SignalPoint(inst, "s", value, obs, k, pub, vintage, source, trust)  # type: ignore[arg-type]


def test_signal_known_after_decision_is_invisible() -> None:
    d = DAYS[10]
    late = sp(1.0, d, known=close_ts(d) + timedelta(hours=1))
    q = ds([late]).query(1, ["s"], close_ts(d))
    assert "s" not in q.values and q.future_rejected == 1
    assert ds([late]).query(1, ["s"], close_ts(DAYS[11])).values["s"].point.value == 1.0


def test_observation_after_decision_is_invisible() -> None:
    q = ds([sp(1.0, DAYS[11], known=close_ts(DAYS[5]))]).query(1, ["s"], close_ts(DAYS[10]))
    assert "s" not in q.values and q.future_rejected == 1


def test_revision_never_replaces_what_was_known_then() -> None:
    obs = DAYS[10]
    v1 = sp(1.0, obs, known=close_ts(DAYS[10]), vintage="v1")
    v2 = sp(5.0, obs, known=close_ts(DAYS[20]), vintage="v2")  # later restatement
    data = ds([v2, v1])
    assert data.query(1, ["s"], close_ts(DAYS[15])).values["s"].point.vintage == "v1"
    assert data.query(1, ["s"], close_ts(DAYS[25])).values["s"].point.value == 5.0


def test_latest_observation_wins_and_older_never_overrides() -> None:
    data = ds([sp(1.0, DAYS[5]), sp(2.0, DAYS[8]), sp(3.0, DAYS[12])])
    assert data.query(1, ["s"], close_ts(DAYS[10])).values["s"].point.value == 2.0


def test_published_only_refused_by_default_and_flagged_when_allowed() -> None:
    p = sp(1.0, DAYS[5], known=None, pub=close_ts(DAYS[5]))
    strict = ds([p]).query(1, ["s"], close_ts(DAYS[10]))
    assert "s" not in strict.values and strict.incomplete_rejected == 1
    lax = ds([p]).query(1, ["s"], close_ts(DAYS[10]), allow_incomplete=True)
    assert lax.values["s"].proof == "PUBLISHED"


def test_no_timestamp_is_never_usable() -> None:
    p = sp(1.0, DAYS[5], known=None, pub=None)
    q = ds([p]).query(1, ["s"], close_ts(DAYS[10]), allow_incomplete=True)
    assert "s" not in q.values and q.incomplete_rejected == 1


def test_unverified_ignored_unless_allowed() -> None:
    p = sp(1.0, DAYS[5], trust=Trust.UNVERIFIED)
    assert ds([p]).query(1, ["s"], close_ts(DAYS[10])).unverified_ignored == 1
    assert "s" in ds([p]).query(1, ["s"], close_ts(DAYS[10]), allow_unverified=True).values


def test_phase6_outputs_cannot_be_verified() -> None:
    with pytest.raises(ValueError, match="Phase 6"):
        sp(1.0, DAYS[5], source="phase6-valuation:valuation-v1")
    ok = sp(1.0, DAYS[5], source="phase6-valuation:valuation-v1", trust=Trust.UNVERIFIED)
    assert ok.trust is Trust.UNVERIFIED


def test_market_level_signal_applies_to_every_instrument() -> None:
    data = ds([sp(0.7, DAYS[5], inst=MARKET)])
    assert data.query(1, ["s"], close_ts(DAYS[10])).values["s"].point.value == 0.7


def test_until_drops_everything_after_end() -> None:
    w = world(n=2)
    cut = w.until(DAYS[100])
    assert max(b.session for b in cut.bars) == DAYS[100]
    assert max(s.observation_date for s in cut.signals) == DAYS[100]
    assert cut.benchmark is not None and cut.benchmark.points[-1].session == DAYS[100]


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_inputs_rejected(bad: float) -> None:
    with pytest.raises(ValueError):
        Bar(1, DAYS[0], bad, 1.0, 1.0, 1.0)
    with pytest.raises(ValueError):
        sp(bad, DAYS[0])
    with pytest.raises(ValueError):
        CorporateAction(1, DAYS[0], "SPLIT", bad)


def test_adjusted_bars_refused_and_bad_bars_detected() -> None:
    with pytest.raises(ValueError, match="raw"):
        Bar(1, DAYS[0], 1.0, 1.0, 1.0, 1.0, adjustment="SPLIT")
    assert Bar(1, DAYS[0], -1.0, 1.0, -1.0, 1.0).problem() == "NON_POSITIVE_PRICE"
    assert Bar(1, DAYS[0], 1.0, 0.5, 1.0, 1.0).problem() == "INCONSISTENT_OHLC"
    assert Bar(1, DAYS[0], 1.0, 1.0, 1.0, 1.0, -5.0).problem() == "NEGATIVE_VOLUME"


def test_duplicate_bars_and_unknown_members_rejected() -> None:
    b = Bar(1, DAYS[0], 1.0, 1.0, 1.0, 1.0)
    uni = Universe("U", (Membership(1, date(2000, 1, 1)),), True)
    with pytest.raises(ValueError, match="duplicate"):
        Dataset("NYSE", [b, b], [instrument(1)], uni)
    with pytest.raises(ValueError, match="without instrument"):
        Dataset("NYSE", [], [], uni)


def test_symbol_history_and_listing() -> None:
    ins = Instrument(3, (("OLD", date(2000, 1, 1), date(2023, 6, 1)),
                         ("NEW", date(2023, 6, 1), None)), date(2000, 1, 1),
                     date(2024, 6, 3), "MERGER", 42.0)  # fmt: skip
    assert ins.symbol_on(date(2023, 5, 31)) == "OLD" and ins.symbol_on(date(2023, 6, 1)) == "NEW"
    assert ins.listed(date(2024, 6, 2)) and not ins.listed(date(2024, 6, 3))
    with pytest.raises(ValueError):
        replace(ins, delist_reason="VANISHED")


def test_universe_membership_history() -> None:
    uni = Universe("U", (Membership(1, date(2022, 1, 1), date(2023, 1, 1)),
                         Membership(2, date(2022, 6, 1))), True)  # fmt: skip
    assert uni.active(date(2022, 3, 1)) == {1}
    assert uni.active(date(2022, 7, 1)) == {1, 2} and uni.active(date(2023, 1, 1)) == {2}


def test_survivorship_assessment_flags() -> None:
    w = world(n=2, point_in_time=False)
    a = survivorship_assessment(w, DAYS[0], DAYS[-1])
    assert any("SURVIVORSHIP_RISK" in f for f in a["flags"])  # type: ignore[attr-defined]
    assert any("NO_DELISTINGS_IN_SAMPLE" in f for f in a["flags"])  # type: ignore[attr-defined]
    assert "not claimed to be eliminated" in str(a["claim"])


def test_fingerprint_is_stable_and_sensitive() -> None:
    assert world(n=2).fingerprint() == world(n=2).fingerprint()
    assert world(n=2).fingerprint() != world(n=2, seed=9).fingerprint()
