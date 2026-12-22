"""Point-in-time return series (WP8-2).

    r_t = close_t / close_{t-1} - 1   (consecutive known sessions of one instrument)

Only points known by `as_of` are used (contract.known_points). Several instruments are aligned
on the PRICE sessions they all have (intersection) and returns are then taken between consecutive
common sessions, so every instrument's return in a row spans the same interval (aligning returns
instead would pair a two-session return over a missing bar with a one-session return). No
forward-filling, no interpolation. Without an exchange calendar a single series cannot tell a
holiday from a missing bar: gaps of more than MAX_GAP_DAYS calendar days are counted and flagged.
A window keeps the latest `window` returns. Fewer than `min_obs` returns -> INSUFFICIENT_DATA,
never a short-sample estimate presented as normal.

Portfolio historical returns use CONSTANT weights (daily rebalanced to the current weights):
    r_p,t = sum_i w_i r_i,t
This is the standard ex-ante risk view of the CURRENT portfolio, not a record of its past.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise

from pqp.portfolio.contract import InstrumentData, known_points
from pqp.portfolio.types import Status, chk

DEFAULT_WINDOW = 252  # UNVALIDATED
MAX_GAP_DAYS = 4  # calendar days between consecutive points (weekend + holiday); more = a gap
MIN_OBS = 60  # UNVALIDATED: fewer returns -> INSUFFICIENT_DATA


@dataclass(frozen=True, slots=True)
class ReturnSeries:
    instrument_id: int
    sessions: tuple[date, ...]  # session of each return (the later bar)
    returns: tuple[float, ...]
    status: Status
    reason: str = ""
    gaps: int = 0  # consecutive points more than MAX_GAP_DAYS apart (possible missing bars)


def returns_of(data: InstrumentData, as_of: datetime, window: int = DEFAULT_WINDOW,
               min_obs: int = MIN_OBS) -> ReturnSeries:  # fmt: skip
    if window < 1 or min_obs < 1:
        raise ValueError("window and min_obs must be >= 1")
    pts = known_points(data, as_of)
    sess: list[date] = []
    rets: list[float] = []
    gaps = 0
    for a, b in pairwise(pts):
        sess.append(b.session)
        rets.append(chk(f"return {data.instrument_id} {b.session}", b.close / a.close - 1))
        gaps += (b.session - a.session).days > MAX_GAP_DAYS
    sess, rets = sess[-window:], rets[-window:]
    if len(rets) < min_obs:
        return ReturnSeries(data.instrument_id, tuple(sess), tuple(rets), Status.INSUFFICIENT_DATA,
                            f"{len(rets)} returns < {min_obs}", gaps)  # fmt: skip
    return ReturnSeries(data.instrument_id, tuple(sess), tuple(rets), Status.OK, "", gaps)


@dataclass(frozen=True, slots=True)
class AlignedReturns:
    ids: tuple[int, ...]
    sessions: tuple[date, ...]
    matrix: tuple[tuple[float, ...], ...]  # [t][i]
    status: Status
    reason: str = ""


def align(datas: Sequence[InstrumentData], as_of: datetime, window: int = DEFAULT_WINDOW,
          min_obs: int = MIN_OBS) -> AlignedReturns:  # fmt: skip
    """Returns between consecutive sessions on which EVERY instrument has a known price."""
    ids = tuple(d.instrument_id for d in datas)
    if not datas:
        return AlignedReturns((), (), (), Status.INSUFFICIENT_DATA, "no series")
    closes = [{p.session: p.close for p in known_points(d, as_of)} for d in datas]
    common = sorted(set.intersection(*(set(c) for c in closes)))
    rows: list[tuple[float, ...]] = []
    for a, b in pairwise(common):
        rows.append(tuple(chk(f"aligned return {i} {b}", c[b] / c[a] - 1)
                          for i, c in zip(ids, closes, strict=True)))  # fmt: skip
    sessions, matrix = tuple(common[1:])[-window:], tuple(rows)[-window:]
    if len(matrix) < min_obs:
        return AlignedReturns(ids, sessions, matrix, Status.INSUFFICIENT_DATA,
                              f"{len(matrix)} common returns < {min_obs}")  # fmt: skip
    return AlignedReturns(ids, sessions, matrix, Status.OK)


def portfolio_returns(aligned: AlignedReturns, weights: Mapping[int, float]) -> tuple[float, ...]:
    """Constant-weight portfolio returns over the aligned sessions (weights of the risky part;
    cash contributes 0 return and is simply the remaining weight)."""
    w = [weights.get(i, 0.0) for i in aligned.ids]
    out: list[float] = []
    for row in aligned.matrix:
        acc = 0.0
        for wi, ri in zip(w, row, strict=True):
            acc = chk("portfolio return", acc + wi * ri)
        out.append(acc)
    return tuple(out)
