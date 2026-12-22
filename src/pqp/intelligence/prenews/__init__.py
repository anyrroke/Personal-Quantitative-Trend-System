"""MI-5B Pre-News Anomaly Detection (2026-12-19) - pure computation.

Finds OBSERVABLE anomalies that may precede major public news (prediction-market probability
moves, abnormal volume / price velocity, options activity, news-source clusters, cross-asset
synchronisation). An anomaly is NEVER treated as inside information, as a leak, as knowledge that
news is coming, or as a trading signal. Only stdlib + pqp.core; no I/O, no network, no database.
"""

from pqp.intelligence.prenews.config import DEFAULT_CONFIG, PreNewsConfig

__all__ = ["DEFAULT_CONFIG", "PreNewsConfig"]
