"""Deterministic detectors: real observations in, Signals out. No signal is produced without
enough history (`min_history`) - then the result is a reason string, never a guess."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pqp.intelligence.prenews.config import PreNewsConfig
from pqp.intelligence.prenews.signals import Family, Signal
from pqp.intelligence.prenews.stats import percentile_rank, persistence, robust_z


@dataclass(frozen=True, slots=True)
class Detection:
    signals: tuple[Signal, ...]
    notes: tuple[str, ...]  # why something was NOT evaluated (insufficient history, ...)


def _qualifies(z: float | None, pct: float | None, cfg: PreNewsConfig) -> bool:
    return (z is not None and abs(z) >= cfg.z_threshold) or (
        pct is not None and (pct >= cfg.percentile_threshold or pct <= 1 - cfg.percentile_threshold)
    )


def probability_moves(
    market: str, event_key: str, points: Sequence[tuple[datetime, float]],
    volumes: Sequence[float], known_lag: timedelta, cfg: PreNewsConfig,
    source: str = "kalshi", affected: tuple[str, ...] = (),
) -> Detection:  # fmt: skip
    """Prediction-market probability change over `prob_horizon_bars` candles, scored against the
    same market's own history of such changes (robust z + percentile). Each candle's
    `known_at` = its end + `known_lag` (candle published after it closes)."""
    h = cfg.prob_horizon_bars
    if len(points) < cfg.min_history + h:
        return Detection((), (f"{market}: {len(points)} candles < {cfg.min_history + h} needed",))
    changes = [points[i][1] - points[i - h][1] for i in range(h, len(points))]
    flags_seq = []
    out = []
    for i in range(cfg.min_history, len(changes)):
        hist, x = changes[:i], changes[i]
        z, pct = robust_z(x, hist, cfg.mad_floor), percentile_rank(x, hist)
        ok = _qualifies(z, pct, cfg)
        flags_seq.append(ok)
        if not ok:
            continue
        t = points[i + h][0]
        vol = sum(volumes[i : i + h + 1]) if volumes else None
        flags: tuple[str, ...] = ("PRICE_IMPLIED_NOT_FORECAST",)
        if vol is not None and vol < cfg.min_market_volume:
            flags += ("LOW_LIQUIDITY",)
        out.append(Signal(Family.PREDICTION_MARKET, "probability_change", market, event_key,
                          f"pm:{event_key}", t, t + known_lag, source,
                          z if z is not None else 0.0, x, pct, len(hist),
                          cfg.reliability.get(source, 0.5), persistence(flags_seq), flags,
                          f"{market}: {x:+.3f} over {h} candles (robust z "
                          f"{'n/a' if z is None else f'{z:.1f}'}, pct {pct:.3f})",
                          affected=affected))  # fmt: skip
    return Detection(tuple(out), ())


def tod_relative_volume(symbol: str, event_key: str,
                        bars: Sequence[tuple[datetime, str, float, float]],
                        cfg: PreNewsConfig, source: str = "yahoo_market",
                        known_lag: timedelta = timedelta(minutes=15)) -> Detection:  # fmt: skip
    """bars = (bar start UTC, session-slot key e.g. 'PRE-0400' / 'REG-0930', close, volume),
    ascending. Relative volume of each bar vs the median volume of the SAME slot over the
    previous `tod_baseline_sessions` sessions (time-of-day adjusted); price velocity of the bar
    (return) as robust z vs the slot's history of returns. Both on one tape -> one group."""
    by_slot: dict[str, list[tuple[float, float]]] = defaultdict(list)  # slot -> (vol, ret)
    out: list[Signal] = []
    notes = []
    prev_close = None
    seq: list[bool] = []
    for t, slot, close, vol in bars:
        ret = (close / prev_close - 1) if prev_close else 0.0
        prev_close = close
        hist = by_slot[slot][-cfg.tod_baseline_sessions :]
        if len(hist) >= max(5, cfg.tod_baseline_sessions // 2):
            vols = sorted(v for v, _ in hist)
            base = vols[len(vols) // 2]
            rvol = vol / base if base > 0 else None
            zr = robust_z(ret, [r for _, r in hist], cfg.mad_floor)
            ok = (rvol is not None and rvol >= cfg.rvol_threshold) or (
                zr is not None and abs(zr) >= cfg.z_threshold)  # fmt: skip
            seq.append(ok)
            if ok:
                strength = max(abs(zr or 0.0), (rvol or 0.0) / cfg.rvol_threshold * cfg.z_threshold)
                out.append(Signal(Family.STOCK, "relative_volume_price_velocity", symbol,
                                  event_key, f"tape:{symbol}", t, t + known_lag, source,
                                  strength, rvol, None, len(hist),
                                  cfg.reliability.get(source, 0.5), persistence(seq),
                                  (("DELAYED_VENDOR_DATA",) if source.startswith("yahoo") else ())
                                  + (("VOLUME_UNAVAILABLE",) if rvol is None else ()),
                                  f"{symbol} {slot}: rvol {rvol and round(rvol, 2)} (slot median "
                                  f"{base:.0f}), return {ret:+.4f} (robust z "
                                  f"{'n/a' if zr is None else f'{zr:.1f}'})"))  # fmt: skip
        by_slot[slot].append((vol, ret))
    if not out and not seq:
        notes.append(f"{symbol}: not enough same-slot history for a time-of-day baseline")
    return Detection(tuple(out), tuple(notes))


def options_activity(symbol: str, event_key: str,
                     snapshots: Sequence[tuple[datetime, float, float, float | None]],
                     cfg: PreNewsConfig, source: str = "yahoo_options") -> Detection:  # fmt: skip
    """snapshots = (time, call volume, put volume, ATM IV) of ONE underlying, ascending. Total
    volume and IV of the newest snapshot vs that underlying's own history (percentile / z)."""
    if len(snapshots) < cfg.min_history + 1:
        note = (f"{symbol}: {len(snapshots)} option snapshots < {cfg.min_history + 1} needed "
                "(no historical options feed)")  # fmt: skip
        return Detection((), (note,))
    *hist, last = snapshots
    tot = [c + p for _, c, p, _ in hist]
    x = last[1] + last[2]
    z, pct = robust_z(x, tot, cfg.mad_floor), percentile_rank(x, tot)
    out = []
    if _qualifies(z, pct, cfg):
        out.append(Signal(Family.OPTIONS, "options_volume", symbol, event_key, f"opt:{symbol}",
                          last[0], last[0], source, z or 0.0, x, pct, len(tot),
                          cfg.reliability.get(source, 0.5), 1, ("NO_SWEEP_BLOCK_DATA",),
                          f"{symbol} options volume {x:.0f} (pct {pct:.3f})"))  # fmt: skip
    return Detection(tuple(out), ())


OFFICIAL_CUES = ("8-k", "form 8-k", "press release", "announces", "board of directors")
RUMOR_CUES = ("report says", "sources say", "people familiar", "in talks", "considering",
              "could", "may ", "rumor", "speculat")  # fmt: skip


def classify_news(headline: str, source_kind: str) -> str:
    h = headline.lower()
    if source_kind == "OFFICIAL" or any(c in h for c in OFFICIAL_CUES[:2]):
        return "OFFICIAL"
    if any(c in h for c in RUMOR_CUES):
        return "RUMOR_UNVERIFIED"
    return "REPORTED"


def news_cluster(entity: str, event_key: str,
                 items: Sequence[tuple[datetime, datetime, str, str, str]],
                 now: datetime, cfg: PreNewsConfig, category: str | None = None,
                 affected: tuple[str, ...] = ()) -> Detection:  # fmt: skip
    """items = (published_at, fetched_at, source, headline, source_kind). Counts DISTINCT sources
    about the entity inside `news_window_s` among items already known at `now`
    (known = fetched_at). An OFFICIAL item yields a verification signal (official=True)."""
    win = timedelta(seconds=cfg.news_window_s)
    known = [i for i in items if i[1] <= now and now - i[0] <= win]
    out = []
    for pub, fetched, src, head, kind in known:
        if classify_news(head, kind) == "OFFICIAL":
            out.append(Signal(Family.CORPORATE, "official_confirmation", entity, event_key,
                              f"official:{event_key}", pub, fetched, src, 10.0, None, None, 0,
                              cfg.reliability.get(src, 0.9), 1, (), head[:160],
                              category, True, affected))  # fmt: skip
    sources = {i[2] for i in known}
    if len(sources) >= cfg.news_min_sources:
        newest = max(known, key=lambda i: i[1])
        rumor = sum(classify_news(i[3], i[4]) == "RUMOR_UNVERIFIED" for i in known)
        out.append(Signal(Family.NEWS, "news_source_cluster", entity, event_key,
                          f"news:{event_key}", newest[0], newest[1], "news-cluster",
                          len(sources) / cfg.news_min_sources * cfg.z_threshold, len(sources),
                          None, len(known), min(0.8, 0.4 + 0.1 * len(sources)), 1,
                          ("CONTAINS_RUMOR",) if rumor else (),
                          f"{len(sources)} distinct sources in {cfg.news_window_s / 3600:.0f} h "
                          f"({rumor} rumor / unverified)", category, False, affected))  # fmt: skip
    return Detection(tuple(out), ())


def cross_asset_sync(event_key: str, moves: dict[str, float | None], t: datetime,
                     known_at: datetime, cfg: PreNewsConfig) -> Detection:  # fmt: skip
    """moves = asset -> robust z of its latest return (None = no data). Synchronisation when at
    least `sync_min_share` of the assets WITH data move the same way with |z| >= sync_z."""
    have = {k: v for k, v in moves.items() if v is not None}
    if len(have) < 3:
        return Detection((), (f"cross-asset: {len(have)} assets with data < 3",))
    up = [k for k, v in have.items() if v >= cfg.sync_z]
    dn = [k for k, v in have.items() if v <= -cfg.sync_z]
    side = up if len(up) >= len(dn) else dn
    share = len(side) / len(have)
    if share < cfg.sync_min_share:
        return Detection((), ())
    return Detection((Signal(Family.CROSS_ASSET, "sector_synchronisation", ",".join(sorted(side)),
                             event_key, f"xasset:{event_key}", t, known_at, "derived",
                             share / cfg.sync_min_share * cfg.z_threshold, share, None, len(have),
                             0.6, 1, (), f"{len(side)}/{len(have)} related assets moved "
                             f"{'up' if side is up else 'down'} together",
                             affected=tuple(sorted(have))),), ())  # fmt: skip
