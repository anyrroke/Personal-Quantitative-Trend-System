"""Phase 6 relative valuation (SYNTHETIC TEST DATA only; peers are artificial and supplied
explicitly - nothing is invented by the code)."""

from dataclasses import replace
from datetime import timedelta

import pytest

from pqp.valuation.relative import (
    MULTIPLES,
    Peer,
    company_multiples,
    history_percentile,
    peer_valuation,
)
from pqp.valuation.types import Status
from tests.unit.phase6.fixtures import (
    AS_OF,
    HIGH_GROWTH,
    LOSS_MAKING,
    NEGATIVE_FCF,
    NORMAL,
    history,
    peers,
)


def test_positive_multiples() -> None:
    m = company_multiples(NORMAL.view())
    eps = 1210 * 0.2 * 0.79 / 102
    assert m["pe"].status is Status.OK and m["pe"].value == pytest.approx(40 / eps)
    assert m["ps"].value == pytest.approx(4000 / 1210)
    assert m["ev_revenue"].value == pytest.approx(3900 / 1210)
    assert m["peg"].status is Status.OK
    assert m["forward_pe"].status is Status.MISSING
    assert set(m) == set(MULTIPLES)


def test_loss_making_multiples_not_applicable_never_zero() -> None:
    m = company_multiples(LOSS_MAKING.view())
    for k in ("pe", "peg", "ev_ebitda", "ev_fcf"):
        assert m[k].status is Status.NOT_APPLICABLE and m[k].value is None, k
    assert "loss-making" in m["pe"].reason
    assert m["ps"].status is Status.OK


def test_negative_fcf_ev_fcf_not_applicable() -> None:
    m = company_multiples(NEGATIVE_FCF.view())
    assert m["ev_fcf"].status is Status.NOT_APPLICABLE and m["ev_fcf"].value is None


def test_extreme_multiples_flagged() -> None:
    m = company_multiples(replace(HIGH_GROWTH, price=4000.0).view())
    assert m["pe"].extreme and m["ps"].extreme


def test_comparable_peers_give_implied_prices() -> None:
    v = NORMAL.view()
    r = peer_valuation(v, peers())
    ev = r.implied["ev_ebitda"]
    assert ev.status is Status.OK and len(ev.peers_used) == 4
    ebitda = 1210 * 0.2 + 1210 * 0.04
    assert ev.peer_median == pytest.approx(14.5)
    assert ev.implied_price == pytest.approx((14.5 * ebitda + 100.0) / 102.0)
    assert r.fair_value_median is not None
    assert r.implied["peg"].status is Status.NOT_APPLICABLE  # reported, not priced


def test_different_sector_or_model_not_comparable() -> None:
    r = peer_valuation(NORMAL.view(), peers(sector="BANKS"))
    assert all(i.status in (Status.NOT_COMPARABLE, Status.NOT_APPLICABLE)
               for i in r.implied.values())  # fmt: skip
    assert all("NOT_COMPARABLE" in why for _, why in r.peers_excluded)
    assert r.fair_value_median is None and r.status is Status.INSUFFICIENT_DATA


def test_too_few_or_no_peers_is_missing() -> None:
    r = peer_valuation(NORMAL.view(), peers(n=2))
    assert r.implied["ev_ebitda"].status is Status.MISSING
    r0 = peer_valuation(NORMAL.view(), [])
    assert r0.implied["pe"].status is Status.MISSING and r0.fair_value_median is None


def test_unknown_company_sector_is_not_comparable() -> None:
    r = peer_valuation(replace(NORMAL, sector=None).view(), peers())
    assert all("unknown" in why for _, why in r.peers_excluded)


def test_peer_data_after_as_of_or_without_known_at_excluded() -> None:
    late = peers(known_at=AS_OF + timedelta(days=1))
    assert len(peer_valuation(NORMAL.view(), late).peers_excluded) == 4
    undated = peers(known_at=None)
    assert len(peer_valuation(NORMAL.view(), undated).peers_excluded) == 4
    assert not peer_valuation(NORMAL.view(mode="CURRENT"), undated).peers_excluded


def test_negative_peer_multiples_ignored_and_company_self_excluded() -> None:
    ps = peers()
    bad = [replace(p, multiples={**p.multiples, "pe": -5.0}) for p in ps]
    r = peer_valuation(NORMAL.view(), bad)
    assert r.implied["pe"].status is Status.MISSING
    me = Peer("ZZVAL", "SOFTWARE", "SUBSCRIPTION", "USD", {"pe": 1.0}, AS_OF)
    assert ("ZZVAL", "the company itself") in peer_valuation(NORMAL.view(), [me]).peers_excluded


def test_loss_maker_pe_not_priced_from_peers() -> None:
    r = peer_valuation(LOSS_MAKING.view(), peers())
    assert r.implied["pe"].status is Status.NOT_APPLICABLE and r.implied["pe"].implied_price is None
    assert r.implied["ps"].status is Status.OK


def test_currency_mismatch_not_comparable() -> None:
    eur = [replace(p, currency="EUR") for p in peers()]
    r = peer_valuation(NORMAL.view(), eur)
    assert all("currency" in why for _, why in r.peers_excluded)


def test_history_percentile_needs_enough_pit_points() -> None:
    v = replace(NORMAL, history=history("pe", [10.0 + i for i in range(10)])).view()
    assert history_percentile(v, "pe", 15.0).status is Status.MISSING
    v2 = replace(NORMAL, history=history("pe", [10.0 + i for i in range(30)])).view()
    hp = history_percentile(v2, "pe", 35.0)
    assert hp.status is Status.OK and hp.percentile == pytest.approx(26 / 30)
