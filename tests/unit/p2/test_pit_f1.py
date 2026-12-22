"""P2 R1 F-1: exact canonical value identity (SYNTHETIC data only)."""

import itertools
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from pqp.market_data.pit.store import (
    FACT_IDENTITY_VERSION,
    ConflictKind,
    PitConflict,
    PitValue,
    PitVersion,
    PointInTimeStore,
    canonical_value,
)

KEY = ("sec_fact", "0000999999", "revenue", ("ANNUAL", date(2024, 10, 1), date(2025, 9, 30)))
PUB = datetime(2025, 11, 14, 22, tzinfo=UTC)
AS_OF = datetime(2026, 6, 1, tzinfo=UTC)


def t(day: int) -> datetime:
    return datetime(2025, 11, day, tzinfo=UTC)


K20 = t(20)


def v(val: str, src: str = "A#t", known: datetime = K20) -> PitVersion:
    return PitVersion(*KEY, Decimal(val), PUB, known, src, publication_rule="sec-pub-v1")


def store_of(*versions: PitVersion) -> PointInTimeStore:
    s = PointInTimeStore()
    s.add_many(versions)
    return s


def same_source(a: str, b: str) -> PointInTimeStore:
    return store_of(v(a), v(b, known=t(21)))


@pytest.mark.parametrize(("a", "b"), [("460", "460.0"), ("460.0", "460.00")])
def test_same_source_equal_numbers_in_different_text_are_one_fact(a: str, b: str) -> None:
    s = same_source(a, b)
    assert len(s) == 1 and s.conflicts() == []
    r = s.resolve(KEY, AS_OF)
    assert isinstance(r, PitValue) and r.value == Decimal(460) and str(r.value) == "460"
    assert s.records(KEY)[0].raw_values == (a, b)  # both original texts kept, in knowledge order


def test_cross_source_equal_numbers_in_different_text_are_the_same_value() -> None:
    r = store_of(v("460", src="A#t"), v("460.0", src="B#t")).resolve(KEY, AS_OF)
    assert isinstance(r, PitValue) and r.value == 460 and r.sources == ("A#t", "B#t")


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("460", "460.01"),
        ("460", "-460"),
        ("0.1", "0.1000000000000000000000000000001"),  # differs beyond 28 significant digits
        ("1234567890123456789012345678901234567890", "1234567890123456789012345678901234567891"),
        ("1E+70", "1.0000000000000000000000000000000001E+70"),
    ],
)
def test_different_numbers_always_conflict(a: str, b: str) -> None:
    s = same_source(a, b)
    r = s.resolve(KEY, AS_OF)
    assert isinstance(r, PitConflict) and r.kind is ConflictKind.SAME_SOURCE
    assert len(s.conflicts()) == 1 and {c.value for c in r.candidates} == {
        canonical_value(Decimal(a)),
        canonical_value(Decimal(b)),
    }
    cross = store_of(v(a, src="A#t"), v(b, src="B#t")).resolve(KEY, AS_OF)
    assert isinstance(cross, PitConflict) and cross.kind is ConflictKind.CROSS_SOURCE


@pytest.mark.parametrize("zero", ["0", "-0", "0.0", "-0.0", "0E+5", "-0E-3"])
def test_zero_and_negative_zero_are_one_value(zero: str) -> None:
    s = same_source("0", zero)
    r = s.resolve(KEY, AS_OF)
    assert isinstance(r, PitValue) and str(r.value) == "0" and s.conflicts() == []


@pytest.mark.parametrize(
    ("text", "canonical"),
    [
        ("4.6E+2", "460"),
        ("46E1", "460"),
        ("0.46E3", "460"),
        ("1E-7", "1E-7"),
        ("0.00000010", "1E-7"),
        ("-1.50E+1", "-15"),
        ("1.0E+70", "1E+70"),  # beyond the plain-notation limit: canonical E-notation
    ],
)
def test_scientific_notation_matches_plain_decimal(text: str, canonical: str) -> None:
    assert str(canonical_value(Decimal(text))) == canonical
    plain = Decimal(canonical)
    r = same_source(str(plain), text).resolve(KEY, AS_OF)
    assert isinstance(r, PitValue) and r.value == plain


def test_high_precision_is_kept_exactly_and_floats_are_refused() -> None:
    text = "12345678901234567890.123456789012345678901234567891"
    assert str(canonical_value(Decimal(text))) == text  # no 28-digit context rounding
    assert str(canonical_value(Decimal(text + "000"))) == text
    with pytest.raises(TypeError, match="Decimal"):
        PitVersion(*KEY, 0.1, PUB, t(20), "A#t")  # type: ignore[arg-type]
    for bad in ["NaN", "sNaN", "Infinity", "-Infinity"]:
        with pytest.raises(ValueError, match="finite"):
            v(bad)


def snapshot(s: PointInTimeStore) -> Any:
    out: list[Any] = []
    for k in [None, t(21), t(23)]:
        r = s.resolve(KEY, AS_OF, k)
        out.append(None if r is None else (type(r).__name__, str(r.value), r.record_ids))
        out.append(None if not isinstance(r, PitValue) else r.version.value_text)
        out.append([(rec.record_id, str(rec.value), rec.raw_values) for rec in s.records(KEY, k)])
        out.append([c.record_ids for c in s.conflicts(k)])
        out.append(s.fingerprint(k))
    return out


def test_order_independence_and_fingerprint_with_mixed_representations() -> None:
    versions = [
        v("460", known=t(20)),
        v("460.0", known=t(21)),
        v("4.6E+2", known=t(21)),  # same instant as 460.0: still a distinct observation
        v("460.00", src="B#t", known=t(20)),
        v("461", known=t(22)),  # a real conflict learned later
    ]
    expected = snapshot(store_of(*versions))
    for perm in itertools.permutations(versions):
        assert snapshot(store_of(*perm)) == expected
    assert expected[6] == "460"  # known_at=t(21): representative = earliest knowledge
    # the text of a value never makes the data fingerprint differ
    assert store_of(v("460")).fingerprint() == store_of(v("460.000")).fingerprint()
    assert store_of(v("460")).fingerprint() != store_of(v("460.01")).fingerprint()


def test_original_value_text_remains_traceable() -> None:
    s = store_of(v("460.0", known=t(20)), v("4.6E+2", known=t(20)), v("460", known=t(25)))
    (rec,) = s.records(KEY)
    assert rec.raw_values == ("4.6E+2", "460.0", "460")  # all three observations kept
    assert [str(o.value) for o in rec.observations] == ["4.6E+2", "460.0", "460"]
    r = s.resolve(KEY, AS_OF)
    assert isinstance(r, PitValue) and r.version.value_text == "4.6E+2"


def test_identity_rule_version_is_recorded() -> None:
    s = store_of(v("460"))
    assert FACT_IDENTITY_VERSION == "fact-id-v2"
    params = s.run_parameters(AS_OF, None, ("sec-standardize-v1",), None)
    assert params.fact_identity_version == FACT_IDENTITY_VERSION
    assert v("460").record_id == v("460.0").record_id != v("460", src="B#t").record_id
