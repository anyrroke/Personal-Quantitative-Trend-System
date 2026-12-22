"""R10-3: the seed proposal is a valid seed extension (ids 1..24 unchanged), and once applied the
market set-up gets VIX and the sector ETFs; regime states carry basis + freshness.
TEST DATA only; the real seed file is not modified (a temporary merged copy is used)."""

from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import yaml

from pqp.services.live_repositories import seed_entries
from pqp.services.research import STATE_LABELS, regime_states

ROOT = Path(__file__).resolve().parents[3]


def merged_seed(tmp: Path) -> Path:
    base = yaml.safe_load((ROOT / "config/watchlist.seed.yaml").read_text())
    prop = yaml.safe_load((ROOT / "config/proposals/watchlist.seed.r10-regime.yaml").read_text())
    base["instruments"] = base["instruments"] + prop["instruments"]
    out = tmp / "seed.yaml"
    out.write_text(yaml.safe_dump(base, sort_keys=False))
    return out


def test_proposal_applied_keeps_ids_and_adds_regime_inputs(tmp_path: Path) -> None:
    """R10-3 was applied on 2026-12-22 (user approval): ids 1..24 unchanged, 25..33 appended."""
    after = seed_entries()
    assert [e.instrument_id for e in after] == list(range(1, 34))
    assert [e.symbol for e in after[:3]] == ["MU", "NVDA", "AMD"] and after[23].symbol == "IWM"
    new = {e.symbol: e for e in after[24:]}
    assert set(new) == {"VIX", "XLK", "XLF", "XLE", "XLU", "XLP", "XLY", "XLV", "XLI"}
    assert new["VIX"].vendor_symbol == "^VIX" and new["VIX"].mapping_verified

    from pqp.core.enums import PriceAdjustment
    from pqp.services.live_repositories import HubMarketSetupRepository
    from tests.unit.r9.test_research_data import FakeHub, series

    hub = FakeHub(bars_cache={"^GSPC": series("^GSPC", 14, [1.0] * 5, PriceAdjustment.NONE)})
    setup = HubMarketSetupRepository(hub, after).get()
    assert setup is not None and setup.vix == new["VIX"].instrument_id
    assert "VIX" not in setup.indices and len(setup.sectors) == 9  # SMH + 8 SPDR sectors


def test_regime_states_report_basis_and_unknown() -> None:
    from datetime import date

    from pqp.intelligence.regime import Inference, Observation

    class R:
        observations: ClassVar[dict[str, Observation]] = {
            "VIX.level": Observation("VIX.level", None, "MISSING", "VIX", None),
            "SPX.structure": Observation("SPX.structure", 0.9, "OK", "SPX", date(2026, 12, 18)),
        }
        inferences = (Inference("RISK_ON", False, 0.5, "uptrend, VIX < 20",
                                ("SPX.structure", "VIX.level")),
                      Inference("TRENDING_UP", True, 1.0, "structure >= 0.8",
                                ("SPX.structure",)))  # fmt: skip

    st = {x["state"]: x for x in regime_states(R())}
    assert st["Risk On"]["status"] == "UNKNOWN" and st["Risk On"]["missing_inputs"] == ["VIX.level"]
    assert st["Bullish"]["status"] == "ACTIVE" and st["Bullish"]["newest_input"] == "2026-12-18"
    assert st["Bullish"]["basis"] == "structure >= 0.8"
    assert set(STATE_LABELS.values()) >= {
        "Bullish",
        "Bearish",
        "Sideways",
        "High Volatility",
        "Risk On",
        "Risk Off",
    }
