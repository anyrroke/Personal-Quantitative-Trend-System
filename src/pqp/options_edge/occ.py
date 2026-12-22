"""OCC option symbols: ROOT + YYMMDD + C/P + strike x 1000 (8 digits), e.g. NVDA261231C00150000."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

OCC_RE = re.compile(r"^([A-Z]{1,6})\s*(\d{6})([CP])(\d{8})$")


def occ_symbol(root: str, expiry: date, cp: str, strike: float) -> str:
    return f"{root}{expiry:%y%m%d}{cp}{round(strike * 1000):08d}"


def parse_occ(code: str) -> dict[str, Any] | None:
    m = OCC_RE.match(code.upper().replace(" ", ""))
    if not m:
        return None
    root, ymd, cp, strike = m.groups()
    try:
        expiry = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:]))
    except ValueError:
        return None
    kind = "CALL" if cp == "C" else "PUT"
    return {"underlying": root, "expiry": expiry.isoformat(), "type": kind,
            "strike": int(strike) / 1000}  # fmt: skip


__all__ = ["OCC_RE", "occ_symbol", "parse_occ"]
