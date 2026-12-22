"""Kenneth R. French Data Library - daily Fama-French factors (public, free, no key).

Files (observed 2026-12-20, real downloads, not guessed):
* F-F_Research_Data_5_Factors_2x3_daily_CSV.zip -> one CSV: a free-text preamble, then the
  header ",Mkt-RF,SMB,HML,RMW,CMA,RF" and rows "YYYYMMDD,  -0.67,  0.00, ..." in PERCENT,
  then a blank line and a copyright line.
* F-F_Momentum_Factor_daily_CSV.zip -> same layout with the header ",Mom" (older files: "Mom   ").
The library is rebuilt monthly from CRSP, so the last date trails today by weeks; the caller
reports that lag. Values are converted to decimals here; a malformed data row raises."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from typing import Any

import httpx

from pqp.market_data.http_client import JsonHttpClient
from pqp.market_data.providers.config import RetryPolicy
from pqp.market_data.providers.errors import DataFormatError

CODE = "french_data_library"
BASE = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp"
FIVE = "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip"
MOM = "F-F_Momentum_Factor_daily_CSV.zip"
USER_AGENT = "PersonalQuantPlatform/1.0 (research; read-only)"
RENAME = {"MKT-RF": "MKT_RF", "SMB": "SMB", "HML": "HML", "RMW": "RMW", "CMA": "CMA",
          "RF": "RF", "MOM": "MOM"}  # fmt: skip


def parse_csv(text: str, name: str) -> dict[date, dict[str, float]]:
    """The daily table of one library CSV, values in decimals."""
    header: list[str] | None = None
    out: dict[date, dict[str, float]] = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.split(",")]
        if header is None:
            if len(cells) > 1 and cells[0] == "" and cells[1]:
                header = [RENAME.get(c.upper(), c.upper()) for c in cells[1:]]
            continue
        if not cells[0]:
            if out:
                break  # the blank line after the daily table
            continue
        if not (len(cells[0]) == 8 and cells[0].isdigit()):
            if out:
                break  # an annual / monthly section would start here
            continue
        if len(cells) - 1 != len(header):
            raise DataFormatError(CODE, f"{name}: row {cells[0]} has {len(cells) - 1} values")
        try:
            d = date(int(cells[0][:4]), int(cells[0][4:6]), int(cells[0][6:]))
            out[d] = {h: float(v) / 100.0 for h, v in zip(header, cells[1:], strict=True)}
        except ValueError as exc:
            raise DataFormatError(CODE, f"{name}: bad row {cells[0]}") from exc
    if header is None or not out:
        raise DataFormatError(CODE, f"{name}: no daily table found")
    return out


def _unzip(content: bytes, name: str) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            csvs = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if len(csvs) != 1:
                raise DataFormatError(CODE, f"{name}: expected one CSV, got {csvs}")
            return z.read(csvs[0]).decode("latin-1")
    except zipfile.BadZipFile as exc:
        raise DataFormatError(CODE, f"{name}: not a zip file") from exc


def merge(five: dict[date, dict[str, float]],
          mom: dict[date, dict[str, float]]) -> dict[date, dict[str, float]]:  # fmt: skip
    """Days present in both files only."""
    return {d: {**five[d], "MOM": mom[d]["MOM"]} for d in sorted(five.keys() & mom.keys())
            if "MOM" in mom[d]}  # fmt: skip


class FrenchLibraryProvider:
    code = CODE

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None,
                 timeout_s: float = 60.0) -> None:  # fmt: skip
        self._http = JsonHttpClient(
            CODE, transport=transport, timeout_s=timeout_s, retry=RetryPolicy(max_attempts=3),
            headers={"User-Agent": USER_AGENT}, follow_redirects=True,
        )  # fmt: skip

    async def _get(self, name: str) -> str:
        content, _ = await self._http.get_bytes(f"{BASE}/{name}", name)
        return _unzip(content, name)

    async def daily_factors(self) -> tuple[dict[date, dict[str, float]], dict[str, Any]]:
        five = parse_csv(await self._get(FIVE), FIVE)
        mom = parse_csv(await self._get(MOM), MOM)
        data = merge(five, mom)
        meta = {"source": CODE, "files": [FIVE, MOM], "fetched_at": datetime.now(UTC).isoformat(),
                "first": min(data).isoformat() if data else None,
                "last": max(data).isoformat() if data else None}  # fmt: skip
        return data, meta


__all__ = ["FrenchLibraryProvider", "merge", "parse_csv"]
