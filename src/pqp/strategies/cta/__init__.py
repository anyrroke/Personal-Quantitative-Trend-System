"""CTA-1: systematic trend following (`cta-v1`). Research signals and SIMULATED positions only -
nothing here connects to a broker or places an order. Pure, deterministic Python: no I/O, no
database, no LLM. Design: docs/project/cta1-design.md."""

from pqp.strategies.cta.config import VERSION, CtaConfig

__all__ = ["VERSION", "CtaConfig"]
