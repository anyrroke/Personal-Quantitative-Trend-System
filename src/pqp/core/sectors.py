"""SEC SIC code -> the sector ETF used as a stock's sector benchmark (`sector-map-v1`).

UNVALIDATED convenience mapping onto the sector funds the watch list collects (SMH and the SPDR
XLK / XLF / XLE / XLU / XLP / XLY / XLV / XLI). Communication services (XLC), materials (XLB) and
real estate (XLRE) are not collected, so their stocks map to the nearest collected fund or to
None (no benchmark, flagged by the factor engine) - never to a guess outside the table.
"""

from __future__ import annotations

SECTOR_MAP_VERSION = "sector-map-v1"

# (first SIC, last SIC, ETF) - first match wins, so specific ranges come first
RANGES: tuple[tuple[int, int, str], ...] = (
    (3674, 3674, "SMH"),  # semiconductors
    (2830, 2836, "XLV"),  # drugs, biological products
    (3841, 3851, "XLV"),  # medical instruments and supplies
    (8000, 8099, "XLV"),  # health services
    (6000, 6799, "XLF"),  # finance, insurance (REITs included: XLRE not collected)
    (1300, 1399, "XLE"),  # oil and gas extraction
    (2900, 2999, "XLE"),  # petroleum refining
    (4900, 4999, "XLU"),  # electric, gas, water utilities
    (2000, 2199, "XLP"),  # food, beverages, tobacco
    (2840, 2844, "XLP"),  # soap, cleaners, cosmetics
    (5400, 5499, "XLP"),  # food stores
    (5912, 5912, "XLP"),  # drug stores
    (3570, 3579, "XLK"),  # computer and office equipment
    (3600, 3699, "XLK"),  # electronic equipment (3674 above)
    (3820, 3829, "XLK"),  # measuring and control instruments
    (7370, 7379, "XLK"),  # computer programming, software, data processing, internet
    (4800, 4899, "XLK"),  # communications (XLC not collected: nearest collected fund)
    (3710, 3716, "XLY"),  # motor vehicles
    (2300, 2399, "XLY"),  # apparel
    (5000, 5999, "XLY"),  # wholesale and retail trade (food / drug stores above)
    (7000, 7099, "XLY"),  # hotels
    (7800, 7999, "XLY"),  # motion pictures, amusement, recreation
    (3400, 3569, "XLI"),  # fabricated metal, industrial machinery
    (3580, 3599, "XLI"),
    (3720, 3799, "XLI"),  # aircraft, ships, railroad equipment
    (4000, 4799, "XLI"),  # transportation
    (1500, 1799, "XLI"),  # construction
    (8700, 8799, "XLI"),  # engineering and management services
)


def sector_etf(sic: str | int | None) -> str | None:
    """The sector benchmark ETF for a SIC code, or None when the table has no entry."""
    try:
        code = int(sic) if sic is not None else None
    except (TypeError, ValueError):
        return None
    if code is None:
        return None
    return next((etf for lo, hi, etf in RANGES if lo <= code <= hi), None)


__all__ = ["RANGES", "SECTOR_MAP_VERSION", "sector_etf"]
