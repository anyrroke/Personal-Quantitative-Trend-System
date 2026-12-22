"""Phase 6 P2-01: overflow- AND underflow-safe median in relative valuation (SYNTHETIC values).

Expected values are computed independently with exact rational arithmetic (fractions.Fraction):
the true midpoint (a + b) / 2 is exact, then rounded once to the nearest float.
"""

import math
import sys
from dataclasses import replace
from fractions import Fraction

import pytest

from pqp.valuation.contract import point_in_time
from pqp.valuation.relative import _median, peer_valuation
from pqp.valuation.types import Status, finite
from tests.unit.phase6.fixtures import AS_OF, NORMAL, peers

TINY = 5e-324  # smallest positive subnormal
SUB = 2.2250738585072014e-308 / 4  # a subnormal well above TINY
MAX = sys.float_info.max


def true_median(xs: list[float]) -> float:
    s = sorted(Fraction(x) for x in xs)
    n = len(s)
    return float(s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


@pytest.mark.parametrize(
    "xs",
    [
        [TINY, TINY],  # old a/2 + b/2 -> 0.0
        [TINY, 3 * TINY],
        [SUB, SUB],
        [SUB, 3 * SUB],
        [-TINY, -TINY],  # negative subnormals
        [-3 * SUB, -SUB],
        [-TINY, TINY],  # mixed signs
        [-SUB, 3 * SUB],
        [MAX, MAX],  # largest finite
        [MAX / 2, MAX],
        [-MAX, -MAX],
        [-MAX, MAX],  # opposite extremes
        [-MAX, MAX / 2],
        [1.0, 2.0, 3.0, 4.0],  # even
        [3.0, 1.0, 2.0],  # odd
        [5.0, 5.0, 5.0, 5.0],  # repeated
        [2.0, 2.0, 7.0, 9.0, 9.0],
        [0.1, 0.2],
        [1.7e308, 1.7e308],  # V-21b original overflow case
        [1e308, 1.6e308],
    ],
)
def test_median_matches_the_exact_midpoint(xs: list[float]) -> None:
    got = _median(xs)
    assert finite(got)
    assert got == true_median(xs)


def test_two_identical_tiny_values_keep_their_value() -> None:
    assert _median([TINY, TINY]) == TINY and _median([-TINY, -TINY]) == -TINY
    assert _median([SUB, SUB]) == SUB


def test_unrepresentable_subnormal_midpoint_is_ordinary_rounding() -> None:
    """(TINY + 2 TINY) / 2 = 1.5 TINY is not representable; the result is one of the two
    neighbours, never 0 and never outside [a, b]."""
    got = _median([TINY, 2 * TINY])
    assert got in (TINY, 2 * TINY)
    assert abs(Fraction(got) - Fraction(3, 2) * Fraction(TINY)) <= Fraction(TINY) / 2


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_and_empty_inputs_are_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        _median([1.0, bad])
    with pytest.raises(ValueError, match="empty"):
        _median([])


def test_v21b_regression_peer_valuation_stays_finite_and_ok() -> None:
    v = point_in_time(NORMAL.input(), AS_OF)
    ps = [replace(p, multiples={"pe": 170.0, "forward_pe": 170.0}) for p in peers()]
    r = peer_valuation(v, ps)
    assert r.status is Status.OK and r.fair_value_median is not None
    assert finite(r.fair_value_median)
    ok = [i.implied_price for i in r.implied.values() if i.implied_price is not None]
    assert r.fair_value_median == true_median(ok)
