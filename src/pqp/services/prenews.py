"""MI-5B service: live pre-news anomaly monitoring over what the hub and the Kalshi feed
collected (read only). Signals -> levels -> one deduplicated alert per event cluster. Nothing is
stated as known / leaked / imminent news (see `pqp.intelligence.prenews.alerts.DISCLAIMER`)."""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pqp.intelligence.prenews.alerts import DISCLAIMER, PreNewsAlertBook, monitoring_interval
from pqp.intelligence.prenews.config import DEFAULT_CONFIG, PreNewsConfig
from pqp.intelligence.prenews.detectors import (
    cross_asset_sync,
    news_cluster,
    probability_moves,
    tod_relative_volume,
)
from pqp.intelligence.prenews.levels import LEVEL_TEXT, AlertLevel, assess
from pqp.intelligence.prenews.signals import Signal
from pqp.intelligence.prenews.stats import robust_z

ET = ZoneInfo("America/New_York")
PROVIDER_MIN_INTERVAL_S: Mapping[str, float] = {"kalshi": 60.0, "yahoo_market": 300.0}
YAHOO = {"SOX": "^SOX", "SPX": "^GSPC", "NDX": "^NDX", "VIX": "^VIX"}  # canonical -> vendor


def _slot(t: datetime) -> str:
    lt = t.astimezone(ET)
    hm = lt.hour * 60 + lt.minute
    return f"{'PRE' if hm < 570 else 'REG' if hm < 960 else 'POST'}-{lt:%H%M}"


def _tape(hub: Any, sym: str) -> list[tuple[datetime, str, float, float]]:
    s = hub.intraday_cache.get((YAHOO.get(sym, sym), "15m"))
    if s is None:
        return []
    return [(b.bar_start_ts, _slot(b.bar_start_ts), float(b.close), float(b.volume or 0))
            for b in s.bars if b.close is not None]  # fmt: skip


class PreNewsService:
    def __init__(self, hub: Any, feed: Any, clusters: Sequence[Mapping[str, Any]],
                 cfg: PreNewsConfig = DEFAULT_CONFIG) -> None:  # fmt: skip
        self.hub, self.feed, self.clusters, self.cfg = hub, feed, list(clusters), cfg
        self.book = PreNewsAlertBook(cfg)
        self.last: dict[str, Any] = {}

    def signals_for(self, cl: Mapping[str, Any], now: datetime) -> tuple[list[Signal], list[str]]:
        key, cfg = cl["event_key"], self.cfg
        affected = (cl["subject"], *cl.get("related", []))
        sigs: list[Signal] = []
        notes: list[str] = []
        for tk, m in self.feed.markets.items():
            if m["cluster"] != key:
                continue
            d = probability_moves(tk, key, m["points"], m["volumes"], timedelta(minutes=1), cfg,
                                  affected=affected)  # fmt: skip
            sigs += d.signals
            notes += d.notes
        tape = _tape(self.hub, cl["subject"])
        if tape:
            d = tod_relative_volume(cl["subject"], key, tape, cfg,
                                    known_lag=timedelta(minutes=30))  # fmt: skip
            sigs += d.signals
            notes += d.notes
            pre = [v for _, sl, _, v in tape if sl.startswith("PRE")]
            if pre and not any(pre):
                notes.append(f"{cl['subject']}: pre-market volume is 0 in the vendor data - "
                             "only price velocity is scored before the open")  # fmt: skip
        else:
            notes.append(f"{cl['subject']}: no 15m bars collected yet")
        zs: dict[str, float | None] = {}
        last_t = None
        for sym in cl.get("related", []):
            bars = _tape(self.hub, sym)
            if len(bars) < 30:
                zs[sym] = None
                continue
            rets = [b[2] / a[2] - 1 for a, b in itertools.pairwise(bars)]
            by: dict[str, list[float]] = defaultdict(list)
            for (_, sl, _, _), r in zip(bars[1:-1], rets[:-1], strict=True):
                by[sl].append(r)
            zs[sym] = robust_z(rets[-1], by[bars[-1][1]][-10:], cfg.mad_floor)
            last_t = bars[-1][0] if last_t is None else max(last_t, bars[-1][0])
        if last_t is not None:
            sigs += cross_asset_sync(key, zs, last_t, last_t + timedelta(minutes=30), cfg).signals
        missing = [s for s, z in zs.items() if z is None]
        if missing:
            notes.append("related assets without data: " + ", ".join(missing))
        store = getattr(self.hub, "news_store", None)
        if store is not None:
            items = []
            for a in store.latest(symbol=cl["subject"], limit=200):
                if a.published_at is None:
                    continue
                items.append((a.published_at, a.fetched_at, a.source_name or a.provider,
                              a.headline, "MEDIA"))  # fmt: skip
            sigs += news_cluster(cl["entity"], key, items, now, cfg, cl.get("category"),
                                 affected).signals  # fmt: skip
        notes.append("options activity: no historical options feed - not scored")
        return sigs, notes

    def evaluate(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or self.hub.clock()
        out = []
        top = AlertLevel.NORMAL
        for cl in self.clusters:
            sigs, notes = self.signals_for(cl, now)
            a = assess(sigs, now, self.cfg)
            top = max(top, a.level)
            alert = self.book.update(cl["event_key"], a, now,
                                     (cl["subject"], *cl.get("related", [])))  # fmt: skip
            kal = []
            for tk, m in sorted(self.feed.markets.items()):
                if m["cluster"] != cl["event_key"] or not m["points"]:
                    continue
                t_last, p_last = m["points"][-1]
                cut = t_last - timedelta(hours=1)
                p_1h = next((p for t, p in reversed(m["points"]) if t <= cut), None)
                kal.append({"ticker": tk, "title": m["title"], "outcome": m["outcome"],
                            "mid": round(p_last, 4), "as_of": t_last.isoformat(),
                            "change_1h": (None if p_1h is None
                                          else round(p_last - p_1h, 4))})  # fmt: skip
            out.append({"event_key": cl["event_key"], "level": int(a.level),
                        "level_text": LEVEL_TEXT[a.level], "evidence": round(a.evidence, 3),
                        "families": list(a.families), "reasons": list(a.reasons),
                        "groups": [{"group": g.group, "family": g.family.value,
                                    "kind": g.signal.kind, "evidence": round(g.evidence, 3),
                                    "source": g.signal.source, "text": g.signal.evidence,
                                    "observed_at": g.signal.observed_at.isoformat(),
                                    "known_at": g.signal.known_at.isoformat(),
                                    "flags": list(g.signal.flags)} for g in a.groups],
                        "alert": None if alert is None else {
                            "alert_id": alert.alert_id, "revision": alert.revision,
                            "first_at": alert.first_at.isoformat(), "text": alert.render()},
                        "kalshi": kal, "notes": sorted(set(notes))})  # fmt: skip
        self.last = {"as_of": now.isoformat(), "rule_version": self.cfg.rule_version,
                     "clusters": out, "disclaimer": DISCLAIMER,
                     "monitoring_interval_s": monitoring_interval(top, self.cfg,
                                                                  PROVIDER_MIN_INTERVAL_S),
                     "feed_errors": dict(self.feed.errors),
                     "feed_checked_at": (self.feed.checked_at.isoformat()
                                         if self.feed.checked_at else None)}  # fmt: skip
        return self.last
