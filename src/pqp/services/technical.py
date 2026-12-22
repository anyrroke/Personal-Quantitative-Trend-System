"""R9-5: technical research view - indicators per timeframe on the point-in-time bars.

Timeframes 15m / 1h / 4h / 1d / 1w. 4h is derived from 1h regular-session bars (see
`pqp.factors.technical.derive_4h`); the others are read as stored. Indicators use FINAL bars
only (a forming bar would make every indicator change under the user); the forming bar is
reported separately. RS is against the market set-up's benchmark on the same timeframe."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.factors.technical import compute, derive_4h, relative_strength
from pqp.factors.types import BarPoint
from pqp.services.bars import MarketDataAccess
from pqp.services.repositories import InstrumentRecord
from pqp.services.result import ContractStatus, ServiceResult, Trust
from pqp.services.shapes import JSON, iso, num

TIMEFRAMES: dict[str, Interval | None] = {"15m": Interval.M15, "1h": Interval.H1, "4h": None,
                                           "1d": Interval.D1, "1w": Interval.W1}  # fmt: skip
WRONG_TF = "timeframe must be one of " + ", ".join(TIMEFRAMES)
INDICATOR_PARAMS: JSON = {
    "ma": [5, 10, 20, 50, 200], "bollinger": {"n": 20, "k": 2.0, "stdev": "population"},
    "rsi": {"n": 14, "method": "Wilder"}, "williams_r": {"n": 14}, "mtm": {"n": 12},
    "ma_mtm": {"n": 6}, "macd": {"fast": 12, "slow": 26, "signal": 9},
    "atr": {"n": 14, "method": "Wilder; intraday session-first bar uses H-L"},
    "volume_ma": {"n": 20}, "rs": {"rebased": 100, "change_n": 20},
    "basis": "UNVALIDATED display defaults (not signals)",
}  # fmt: skip


def _bars(data: MarketDataAccess, inst: InstrumentRecord, tf: str, as_of: datetime
          ) -> tuple[list[BarPoint], str | None, Any, list[str]]:  # fmt: skip
    """(bars, source, raw series, flags) for one timeframe."""
    iv = TIMEFRAMES[tf]
    flags: list[str] = []
    if iv is not None:
        s = data.series(inst.instrument_id, iv, as_of)
        raw = data.raw(inst.instrument_id, iv)
        return (list(s.bars) if s else []), (s.source if s else None), raw, flags
    s = data.series(inst.instrument_id, Interval.H1, as_of)
    raw = data.raw(inst.instrument_id, Interval.H1)
    if s is None:
        return [], None, raw, flags
    cal = get_calendar(inst.calendar_code)

    def session_of(d: date) -> tuple[datetime, datetime] | None:
        sess = cal.session(d)
        return None if sess is None else (sess.regular_open, sess.regular_close)

    d = derive_4h(s.bars, session_of, cal.local_date)
    if d.incomplete:
        flags.append(f"4H_INCOMPLETE_BUCKETS:{d.incomplete}")
    return list(d.bars), f"{s.source}; 4h derived from 1h (regular session, NYSE grid)", raw, flags


def technical_view(
    data: MarketDataAccess, inst: InstrumentRecord, tf: str, as_of: datetime,
    benchmarks: Sequence[InstrumentRecord], limit: int,
) -> ServiceResult[JSON]:  # fmt: skip
    if tf not in TIMEFRAMES:
        return ServiceResult(ContractStatus.INVALID_INPUT, None, Trust.VERIFIED, as_of,
                             flags=(f"UNKNOWN_TIMEFRAME:{tf}",),
                             errors=(WRONG_TF,))  # fmt: skip
    bars, source, raw, flags = _bars(data, inst, tf, as_of)
    final = [b for b in bars if b.is_final]
    forming = next((b for b in reversed(bars) if not b.is_final), None)
    if not final:
        return ServiceResult(ContractStatus.INSUFFICIENT_DATA, None, Trust.VERIFIED, as_of,
                             flags=(f"NO_BARS:{tf}", *flags))  # fmt: skip
    cal = get_calendar(inst.calendar_code)
    intraday = tf in ("15m", "1h", "4h")
    first = ([i == 0 or cal.local_date(final[i].ts) != cal.local_date(final[i - 1].ts)
              for i in range(len(final))] if intraday else None)  # fmt: skip
    # R9 audit: RS against EVERY configured benchmark (index + sector ETFs), each on the same
    # timeframe and only on bars present in both series; the first one is the primary "rs"
    maps: list[tuple[InstrumentRecord, dict[Any, float]]] = []
    for bm in benchmarks:
        if bm.instrument_id == inst.instrument_id:
            continue
        bb, _, _, _ = _bars(data, bm, tf, as_of)
        m = {b.ts: b.close for b in bb if b.is_final}
        if m:
            maps.append((bm, m))
        else:
            flags.append(f"RS_BENCHMARK_MISSING:{bm.symbol}")
    ind = compute(final, first, maps[0][1] if maps else None)
    for bm, m in maps[1:]:
        extra = relative_strength([b.ts for b in final], [b.close for b in final], m)
        ind[f"rs_{bm.symbol}"] = extra["rs"]
        ind[f"rs_change_20_{bm.symbol}"] = extra["rs_change_20"]
    start = max(0, len(final) - limit)
    rows = [{"ts": iso(b.ts), "open": num(b.open), "high": num(b.high), "low": num(b.low),
             "close": num(b.close), **{k: num(v[i]) for k, v in ind.items()}}
            for i, b in enumerate(final) if i >= start]  # fmt: skip
    latest = rows[-1]
    undefined = sorted(k for k in ind if latest.get(k) is None)
    status = ContractStatus.PARTIAL if undefined else ContractStatus.OK
    if undefined:
        flags.append("UNDEFINED_AT_LATEST:" + ",".join(undefined))
    trust = Trust.VERIFIED if raw is not None and raw.trust == "VERIFIED" else Trust.UNVERIFIED
    value: JSON = {
        "instrument_id": inst.instrument_id, "symbol": inst.symbol, "timeframe": tf,
        "bars_used": len(final), "rows": rows, "latest": latest,
        "forming_bar": None if forming is None else {"ts": iso(forming.ts),
                                                     "close": num(forming.close)},
        "benchmark": maps[0][0].symbol if maps else None,
        "benchmarks": [bm.symbol for bm, _ in maps],
        "params": INDICATOR_PARAMS,
    }  # fmt: skip
    # known_at left unset: a bar START is not its knowledge time (the bar endpoint carries it)
    return ServiceResult(status, value, trust, as_of, None, (source or "UNKNOWN",),
                         tuple(flags))  # fmt: skip


def timeframes() -> Sequence[str]:
    return tuple(TIMEFRAMES)
