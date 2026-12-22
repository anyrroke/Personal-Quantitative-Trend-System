"""OtmScanService + GET /api/v1/options/otm-scan (integration through the real API stack with
hand-made chains), the Cboe normaliser and the point-in-time history. No network, no
database, no orders."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from pqp.api.config import ApiConfig
from pqp.api.container import build_container
from pqp.auth.models import Permission
from pqp.auth.service import create_user
from pqp.market_data.options.normalize import from_cboe
from pqp.market_data.providers.cboe import FullChain, OptionQuote
from pqp.options_edge.otm import OtmFilter
from pqp.options_intel.contracts import ChainSnapshot
from pqp.services.otm import OtmScanService
from pqp.services.otm_history import OtmHistory
from pqp.services.result import ContractStatus
from tests.unit.otm.test_otm_engine import opt
from tests.unit.phase9.conftest import PASSWORD, Clock, login, make_auth, make_client
from tests.unit.phase9.synthetic import repositories

NOW = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(f"otm test attempted a network connection: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield


def snapshot(volume_scale: float = 1.0) -> ChainSnapshot:
    cs = (
        opt(130.0, "CALL", 30, delta=0.04, last=0.5, volume=5000.0 * volume_scale, oi=1000.0),
        opt(115.0, "CALL", 30, delta=0.25, volume=200.0),
        opt(100.0, "CALL", 30, delta=0.52),
        opt(80.0, "PUT", 30, delta=-0.08, volume=50.0),
        opt(90.0, "CALL", -2, delta=0.9),  # expired
    )
    return ChainSnapshot("TEST", "cboe", NOW, 100.0, "test spot", cs, ("DELAYED_15_MIN",))


class Loader:
    def __init__(self, fail: bool = False, delay: float = 0.0) -> None:
        self.calls, self.fail, self.delay, self.scale = 0, fail, delay, 1.0

    async def __call__(self, symbol: str) -> dict[str, Any]:
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.fail:
            raise LookupError("cboe: ConnectError; yahoo_market: ConnectError")
        return {"snapshot": snapshot(self.scale), "prev_close": {}, "provider": "cboe",
                "spot_at": NOW - timedelta(minutes=15), "errors": {}}  # fmt: skip


def svc(loader: Loader, history: OtmHistory | None = None,
        now: list[datetime] | None = None) -> OtmScanService:  # fmt: skip
    clock = now or [NOW]
    return OtmScanService(lambda: clock[0], loader, history or OtmHistory(None))


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_scan_classifies_filters_and_reports_its_inputs() -> None:
    r = run(svc(Loader()).scan("test", OtmFilter(classes=("EXTREME_OTM", "DEEP_OTM",
                                                         "VERY_DEEP_OTM"))))  # fmt: skip
    v = r.value
    assert r.status is ContractStatus.PARTIAL  # no history yet
    assert r.trust.value == "UNVERIFIED"
    assert {"NO_ADVICE", "FLOW_DIRECTION_UNKNOWN", "HISTORY_UNAVAILABLE"} <= set(r.flags)
    assert v["counts"]["contracts"] == 4 and v["counts"]["expired_excluded"] == 1
    assert [x["classification"] for x in v["rows"]] == ["EXTREME_OTM", "VERY_DEEP_OTM"]
    assert v["rows"][0]["contract"].endswith("C00130000")  # largest premium first
    assert v["field_availability"]["greeks"] == "VENDOR"
    assert v["version"] == "otm-scan-v1"


def test_no_data_source_answers_data_source_unavailable_never_fake_rows() -> None:
    r = run(svc(Loader(fail=True)).scan("NVDA"))
    assert r.status is ContractStatus.INSUFFICIENT_DATA
    assert "DATA_SOURCE_UNAVAILABLE" in r.flags
    assert r.value["error"] == "DATA_SOURCE_UNAVAILABLE" and r.value["rows"] == []
    assert "cboe" in r.errors[0]


def test_history_is_point_in_time_and_drives_the_history_rules(tmp_path: Path) -> None:
    hist = OtmHistory(tmp_path)
    loader, now = Loader(), [NOW]
    loader.scale = 0.1  # yesterday: 500 contracts on the 130 call
    run(svc(loader, hist, now).scan("TEST"))
    assert (tmp_path / "TEST.json").exists()
    # the same session again: its own snapshot is NOT history for itself
    again = run(svc(loader, OtmHistory(tmp_path), now).scan("TEST"))
    assert again.value["history_sessions"] == 0
    # next session, volume x 10
    loader.scale, nxt = 1.0, [NOW + timedelta(days=1)]

    async def later() -> dict[str, Any]:
        s = svc(loader, OtmHistory(tmp_path), nxt)
        s._loader = _shifted(loader, timedelta(days=1))  # type: ignore[assignment]
        return (await s.scan("TEST")).value  # type: ignore[no-any-return]

    v = run(later())
    assert v["history_sessions"] == 1
    top = v["rows"][0]
    # OI and IV unchanged since yesterday: the rules ran and found nothing
    assert "OI_CHANGE" not in top["signals"] and "OI_CHANGE" not in top["not_evaluated"]
    assert "IV_JUMP" not in top["signals"] and "IV_JUMP" not in top["not_evaluated"]
    assert "VOLUME_ABOVE_HISTORY" in top["not_evaluated"]  # one session < 3 required


def _shifted(loader: Loader, by: timedelta) -> Any:
    async def call(symbol: str) -> dict[str, Any]:
        got = await loader(symbol)
        snap = got["snapshot"]
        cs = tuple(replace(c, trade_timestamp=c.trade_timestamp + by) for c in snap.contracts
                   if c.trade_timestamp)  # fmt: skip
        return {**got, "snapshot": replace(snap, contracts=cs), "spot_at": got["spot_at"] + by}

    return call


def test_cache_and_shared_fetch() -> None:
    loader = Loader(delay=0.05)
    s = svc(loader)

    async def both() -> None:
        await asyncio.gather(s.scan("TEST"), s.scan("TEST"))
        await s.scan("TEST", OtmFilter(option_type="PUT"))

    run(both())
    assert loader.calls == 1


def test_contract_detail_and_unknown_contract() -> None:
    from pqp.services.errors import NotFoundError

    s = svc(Loader())
    code = run(s.scan("TEST")).value["rows"][0]["contract"]
    d = run(s.contract("TEST", code)).value
    assert d["contract"] == code and d["iv_history"] == []
    assert d["iv_history_note"] == "IV_HISTORY_UNAVAILABLE"
    assert d["risk"]["note"].startswith("Delta is not the probability")
    with pytest.raises(NotFoundError):
        run(s.contract("TEST", "TEST270101C00999000"))


def test_cboe_normaliser_keeps_vendor_greeks_and_reads_ask_zero_as_no_offer() -> None:
    def q(code: str, **kw: Any) -> OptionQuote:
        base: dict[str, Any] = dict(contract=code, underlying="NVDA", expiry=date(2027, 1, 15),
                                    right="CALL", strike=Decimal("150"), last=Decimal("1.2"),
                                    bid=Decimal("1.1"), ask=Decimal("1.3"), volume=Decimal("10"),
                                    open_interest=Decimal("100"),
                                    implied_volatility=Decimal("0.5"),
                                    last_trade_at=NOW, currency="USD", delta=Decimal("0.2"),
                                    gamma=Decimal("0.01"), theta=Decimal("-0.05"),
                                    vega=Decimal("0.1"), rho=Decimal("0.02"))  # fmt: skip
        base.update(kw)
        return OptionQuote(**base)

    chain = FullChain("NVDA", NOW, Decimal("134.6"), NOW, NOW,
                      (q("NVDA270115C00150000"),
                       q("B1VDA270115C00150000", ask=Decimal("0"), delta=None)))  # fmt: skip
    snap = from_cboe(chain, now=NOW)
    a, b = snap.contracts
    assert a.delta == 0.2 and a.greeks_basis.value == "VENDOR" and a.vega == 0.1
    assert snap.underlying_price == pytest.approx(134.6) and snap.provider == "cboe"
    assert b.ask is None and "NO_ASK" in b.quality_flags
    assert b.data_quality_status.value != "INVALID" and b.greeks_basis.value == "NOT_PROVIDED"


# API --------------------------------------------------------------------------------------


def client(loader: Loader) -> Any:
    clk = Clock(NOW)
    auth = make_auth(clk)
    create_user(auth, "alice", PASSWORD, frozenset(Permission))
    c = build_container(ApiConfig(app_env="test"), repositories(), auth, clk)
    c = replace(c, services=replace(c.services, otm=svc(loader)))
    cl = make_client(c)
    login(cl)
    return cl


def test_api_needs_login_validates_and_serves() -> None:
    clk = Clock(NOW)
    anon = make_client(build_container(ApiConfig(app_env="test"), repositories(),
                                       make_auth(clk), clk))  # fmt: skip
    assert anon.get("/api/v1/options/otm-scan/NVDA").status_code == 401
    cl = client(Loader())
    assert cl.get("/api/v1/options/otm-scan/1BAD").status_code == 422
    assert cl.get("/api/v1/options/otm-scan/TEST?option_type=both").status_code == 422
    assert cl.get("/api/v1/options/otm-scan/TEST?classes=WEIRD").status_code == 400
    assert cl.get("/api/v1/options/otm-scan/TEST?sort=nonsense").status_code == 400
    r = cl.get("/api/v1/options/otm-scan/test?option_type=call&delta_max=0.1&sort=otm")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["meta"]["trust"] == "UNVERIFIED"
    assert [x["strike"] for x in body["data"]["rows"]] == [130.0]
    code = body["data"]["rows"][0]["contract"]
    d = cl.get(f"/api/v1/options/otm-scan/TEST/contract/{code}")
    assert d.status_code == 200 and d.json()["data"]["classification"] == "EXTREME_OTM"
    assert cl.get("/api/v1/options/otm-scan/TEST/contract/TEST270101C00999000").status_code == 404


def test_api_without_a_data_source_reports_the_error_state() -> None:
    body = client(Loader(fail=True)).get("/api/v1/options/otm-scan/NVDA").json()
    assert body["meta"]["status"] == "INSUFFICIENT_DATA"
    assert "DATA_SOURCE_UNAVAILABLE" in body["meta"]["flags"]
    assert body["data"]["rows"] == []
