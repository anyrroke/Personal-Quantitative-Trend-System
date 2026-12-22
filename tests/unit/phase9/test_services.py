"""Service layer (WP9-0 / WP9-6): empty runtime repositories, real engine outputs on
SYNTHETIC-TEST-DATA, and status propagation (kept or worsened, never improved)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from pqp.backtest.engine import run_backtest
from pqp.calendar import get_calendar
from pqp.core.enums import Interval
from pqp.factors import FactorInput, evaluate
from pqp.intelligence.opportunity import Opportunity, detect
from pqp.intelligence.risk import RiskAction, RiskScore, stock_risk
from pqp.intelligence.types import SignalStatus
from pqp.portfolio.report import build_portfolio_report
from pqp.portfolio.types import Status as P8Status
from pqp.services.backtests import BacktestRequest, RuleRequest, StrategyRequest
from pqp.services.bars import final_bars, period_close, to_price_points, visible_bars
from pqp.services.container import (
    Repositories,
    ServiceContainer,
    build_services,
    empty_repositories,
)
from pqp.services.errors import InvalidRequestError, NotFoundError
from pqp.services.paging import PageRequest, decode_cursor, encode_cursor, paginate
from pqp.services.portfolio import AnalysisRequest, SizingInput
from pqp.services.repositories import (
    BarSeries,
    HoldingRecord,
    InMemoryReportRepository,
    ReportRecord,
    StoredBar,
)
from pqp.services.result import (
    NO_DATA_SOURCE_CONFIGURED,
    STATUS_ORDER,
    ContractStatus,
    ServiceResult,
    Trust,
)
from pqp.services.scheduler import FAILED, QUEUED, SUCCEEDED, JobOutcome, LocalScheduler
from pqp.services.status_map import map_status
from pqp.valuation.report import build_report as phase6_build_report
from pqp.valuation.types import PitStatus
from pqp.valuation.types import Status as P6Status
from tests.unit.phase9.synthetic import DECISION_TIME, LABEL, repositories

CAL = get_calendar("NYSE")
SVC = "pqp.services"
INSUFFICIENT = ContractStatus.INSUFFICIENT_DATA

OWNER = "user-owner-1"  # every owner-scoped call names its owner (P9R-14)


def services(repos: Repositories | None = None, at: datetime = DECISION_TIME) -> ServiceContainer:
    return build_services(repos or repositories(), auth_store="TEST", clock=lambda: at)


@pytest.fixture(scope="module")
def full() -> ServiceContainer:
    return services()


# ---- runtime: no data source -----------------------------------------------------------------


def test_runtime_repositories_are_empty_and_every_research_call_says_so() -> None:
    s = services(empty_repositories())
    page = PageRequest()
    results: list[ServiceResult[Any]] = [
        s.market.overview(),
        s.watchlists.list(page),
        s.watchlists.detail("x", page),
        s.instruments.detail(1),
        s.instruments.bars(1, Interval.D1, page),
        s.instruments.intelligence(1),
        s.valuation.valuation(1),
        s.portfolio.stored(),
        s.portfolio.risk(),
        s.feed.feed(page),
        s.backtests.submit(
            BacktestRequest(
                StrategyRequest("z", "1", (RuleRequest("momentum", ">", 0.0),)),
                date(2024, 1, 2),
                date(2024, 3, 1),
            ),
            OWNER,
        ),
        s.portfolio.analyse(AnalysisRequest("USD", 1.0, ())),
    ]
    for r in results:
        assert r.status is INSUFFICIENT
        assert r.value is None
        assert NO_DATA_SOURCE_CONFIGURED in r.flags
    assert s.valuation.valuation(1).trust is Trust.UNVERIFIED


# ---- real engine outputs ----------------------------------------------------------------------


def test_instrument_detail_matches_the_factor_library(full: ServiceContainer) -> None:
    r = full.instruments.detail(1)
    repo = full.repositories
    inst = repo.instruments.get(1)
    assert inst is not None and r.value is not None
    from pqp.services.bars import MarketDataAccess

    series, _ = MarketDataAccess(repo.instruments, repo.prices).series_map(inst, DECISION_TIME)
    ctx = full.market.context(DECISION_TIME)
    assert ctx is not None and ctx.benchmark_daily is not None
    direct = evaluate(FactorInput(DECISION_TIME, series, {Interval.D1: ctx.benchmark_daily}))
    assert r.value["momentum"]["score"] == direct.momentum.score
    assert r.value["entry_safety"]["score"] == direct.entry_safety.score
    assert r.value["symbol"] == "ZZS1" and r.known_at is not None
    assert r.known_at <= DECISION_TIME
    assert {p["interval"] for p in r.value["periods"]} == {"5m", "15m", "1h", "1d", "1w"}


def test_market_overview_uses_the_regime_engine(full: ServiceContainer) -> None:
    r = full.market.overview()
    assert r.value is not None and r.status in (ContractStatus.OK, ContractStatus.PARTIAL)
    assert r.value["regime"]["primary"] != ""
    assert r.value["market_risk"]["level"] in ("R0", "R1", "R2", "R3", "R4", None)
    assert {i["symbol"] for i in r.value["indices"]} == {"SPX", "NDX", "DJI", "RUT"}
    assert LABEL in r.sources


def test_intelligence_signals_are_unverified_and_never_ok(full: ServiceContainer) -> None:
    r = full.instruments.intelligence(1)
    assert r.value is not None
    if r.value["opportunities"]:
        assert r.trust is Trust.UNVERIFIED and r.status is not ContractStatus.OK
    assert r.value["news"] and r.value["news"][0]["title"]
    no_news = full.instruments.intelligence(2)
    assert "NEWS_FEED_UNAVAILABLE" in no_news.flags  # RR-08: unknown, not "no news"


def test_watchlist_and_feed(full: ServiceContainer) -> None:
    r = full.watchlists.detail("core", PageRequest(2))
    assert r.value is not None and len(r.value["rows"]) == 2 and r.page is not None
    assert r.page.next_cursor is not None
    r2 = full.watchlists.detail("core", PageRequest(2, r.page.next_cursor))
    assert r2.value is not None and [x["instrument_id"] for x in r2.value["rows"]] == [3, 4]
    with pytest.raises(NotFoundError):
        full.watchlists.detail("missing", PageRequest())
    f = full.feed.feed(PageRequest())
    assert f.value is not None and set(f.value) == {"alerts", "opportunities"}


def test_unknown_instrument_is_not_found(full: ServiceContainer) -> None:
    with pytest.raises(NotFoundError):
        full.instruments.detail(999)
    with pytest.raises(NotFoundError):
        full.valuation.valuation(999)


def test_unverified_market_data_make_results_unverified() -> None:
    s = services(repositories(unverified=True))
    r = s.instruments.detail(2)
    assert r.trust is Trust.UNVERIFIED and r.status is not ContractStatus.OK
    p = s.portfolio.stored()
    assert p.trust is Trust.UNVERIFIED and p.status is not ContractStatus.OK


def test_missing_market_context_is_flagged() -> None:
    s = services(repositories(market=False))
    r = s.instruments.intelligence(1)
    assert "MARKET_CONTEXT_UNAVAILABLE" in r.flags
    assert s.market.overview().status is INSUFFICIENT


# ---- valuation: always UNVERIFIED, disabled downstream ---------------------------------------


def test_valuation_is_unverified_even_when_the_engine_is_ok(full: ServiceContainer) -> None:
    r = full.valuation.valuation(1)
    assert r.value is not None
    assert r.trust is Trust.UNVERIFIED and r.status is not ContractStatus.OK
    assert r.value["disabled_downstream"] is True
    assert [s["name"] for s in r.value["scenarios"]] == ["BULL", "BASE", "BEAR"]
    assert r.value["valuation_status"] in (
        "UNDERVALUED",
        "FAIRLY_VALUED",
        "OVERVALUED",
        "SEVERELY_OVERVALUED",
    )
    assert len(r.value["sensitivity"]) == 9 and r.value["wacc"] == pytest.approx(0.09)
    assert r.value["data_status"] == "COMPLETE"
    assert any(f.startswith("VALUATION_UNVERIFIED") for f in r.flags)


def test_valuation_matches_the_phase6_engine(full: ServiceContainer) -> None:
    from pqp.valuation.contract import point_in_time
    from pqp.valuation.report import build_report as phase6_report
    from tests.unit.phase9.synthetic import valuation_case

    case = valuation_case()
    direct = phase6_report(
        point_in_time(case.input, DECISION_TIME), case.bear, case.base, case.bull, case.peers
    )
    r = full.valuation.valuation(1)
    assert r.value is not None
    assert r.value["fair_value"] == direct.margin.base_value
    assert r.value["margin_of_safety"] == direct.margin.margin_of_safety


def test_valuation_is_point_in_time() -> None:
    early = services(at=datetime(2023, 1, 2, 22, 0, tzinfo=DECISION_TIME.tzinfo))
    r = early.valuation.valuation(1)  # no financial statement was public yet
    assert r.status is not ContractStatus.OK and r.trust is Trust.UNVERIFIED
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(INSUFFICIENT)
    assert services().valuation.valuation(2).flags[0] == "NO_VALUATION_INPUT"


@pytest.mark.parametrize("st", list(P6Status))
def test_valuation_status_propagates(monkeypatch: pytest.MonkeyPatch, st: P6Status) -> None:
    real = phase6_build_report
    monkeypatch.setattr(
        f"{SVC}.valuation.build_report", lambda *a, **k: replace(real(*a, **k), status=st)
    )
    r = services().valuation.valuation(1)
    lower = map_status("phase6.status", st)
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(lower)
    assert r.status is not ContractStatus.OK and r.trust is Trust.UNVERIFIED


@pytest.mark.parametrize("pit", list(PitStatus))
def test_valuation_pit_status_propagates(monkeypatch: pytest.MonkeyPatch, pit: PitStatus) -> None:
    real = phase6_build_report
    monkeypatch.setattr(
        f"{SVC}.valuation.build_report", lambda *a, **k: replace(real(*a, **k), pit_status=pit)
    )
    r = services().valuation.valuation(1)
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(map_status("phase6.pit", pit))
    assert r.status is not ContractStatus.OK


# ---- propagation from Phase 5 / 7 / 8 -----------------------------------------------------------


@pytest.mark.parametrize("sig", list(SignalStatus))
def test_phase5_signal_status_propagates(
    monkeypatch: pytest.MonkeyPatch, sig: SignalStatus
) -> None:
    real = detect

    def fake(*a: Any, **k: Any) -> list[Opportunity]:
        return [replace(o, status=sig) for o in real(*a, **k)]

    monkeypatch.setattr(f"{SVC}.analysis.detect", fake)
    r = services().instruments.intelligence(1)
    assert r.value is not None and r.value["opportunities"], "fixture must produce a signal"
    lower = map_status("phase5.signal", sig)
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(lower)
    if sig is not SignalStatus.OK:
        assert r.status is not ContractStatus.OK


@pytest.mark.parametrize("risk_status", ["OK", "INSUFFICIENT_DATA", "DEFERRED", "BOGUS"])
def test_phase5_risk_status_propagates(monkeypatch: pytest.MonkeyPatch, risk_status: str) -> None:
    real = stock_risk

    def fake(*a: Any, **k: Any) -> tuple[RiskScore, RiskAction, tuple[str, ...]]:
        score, action, reasons = real(*a, **k)
        return replace(score, status=risk_status), action, reasons

    monkeypatch.setattr(f"{SVC}.analysis.stock_risk", fake)
    r = services().instruments.intelligence(2)
    lower = map_status("phase5.risk", risk_status)
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(lower)


@pytest.mark.parametrize("st", list(P8Status))
def test_phase8_status_propagates(monkeypatch: pytest.MonkeyPatch, st: P8Status) -> None:
    real = build_portfolio_report
    monkeypatch.setattr(
        f"{SVC}.portfolio.build_portfolio_report",
        lambda *a, **k: replace(real(*a, **k), status=st),
    )
    s = services()
    for r in (s.portfolio.stored(), s.portfolio.risk()):
        lower = map_status("phase8.status", st)
        assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(lower)
        if st is not P8Status.OK:
            assert r.status is not ContractStatus.OK


@pytest.mark.parametrize("st", ["OK", "PARTIAL", "INSUFFICIENT_DATA", "INVALID_INPUT"])
def test_phase7_status_and_trust_propagate(monkeypatch: pytest.MonkeyPatch, st: str) -> None:
    from pqp.backtest.types import Status as P7Status

    real = run_backtest
    monkeypatch.setattr(
        f"{SVC}.backtests.run_backtest",
        lambda *a: replace(real(*a), status=P7Status(st), unverified_inputs_used=True),
    )
    r = services().backtests.submit(_bt(), OWNER)
    assert r.trust is Trust.UNVERIFIED and r.status is not ContractStatus.OK
    assert STATUS_ORDER.index(r.status) >= STATUS_ORDER.index(map_status("phase7.status", st))


# ---- portfolio / sizing / back-tests


def test_portfolio_matches_phase8_and_never_values_unknown_at_zero(full: ServiceContainer) -> None:
    r = full.portfolio.analyse(
        AnalysisRequest(
            "USD",
            1000.0,
            (HoldingRecord(1, "ZZS1", 10.0), HoldingRecord(77, "ZZNONE", 5.0)),
            None,
            "EQUAL_WEIGHT",
        )
    )
    assert r.value is not None and r.status is INSUFFICIENT
    assert r.value["total_value"] is None
    none = next(p for p in r.value["positions"] if p["symbol"] == "ZZNONE")
    assert none["market_value"] is None and "NO_MARKET_DATA" in none["flags"]


def test_portfolio_optimization_and_limits(full: ServiceContainer) -> None:
    r = full.portfolio.analyse(
        AnalysisRequest(
            "USD",
            5000.0,
            (HoldingRecord(1, "ZZS1", 10.0), HoldingRecord(3, "ZZS3", 5.0)),
            None,
            "MIN_VARIANCE",
            0.8,
        )
    )
    assert r.value is not None and r.value["optimization"] is not None
    assert set(r.value["optimization"]["weights"]) == {"ZZS1", "ZZS3"}
    assert r.value["limits"] and r.value["risk"]["volatility"] is not None


def test_sizing_suggestion_and_invalid_input(full: ServiceContainer) -> None:
    ok = full.portfolio.sizing(
        SizingInput(
            "ZZSYN", 100.0, 100_000.0, 50_000.0, atr=2.0, asset_volatility=0.3, adv_shares=1e5
        )
    )
    assert ok.value is not None and isinstance(ok.value["shares"], int)
    bad = full.portfolio.sizing(SizingInput("ZZSYN", -1.0, 100_000.0, 50_000.0))
    assert bad.status is ContractStatus.INVALID_INPUT and bad.errors


def _bt(**kw: object) -> BacktestRequest:
    strat = StrategyRequest("ZZ-MOM", "1", (RuleRequest("momentum", ">", -1.0),), "momentum", 2)
    base = {"strategy": strat, "start": date(2022, 1, 3), "end": date(2023, 6, 30)}
    base.update(kw)
    return BacktestRequest(**base)  # type: ignore[arg-type]


def test_backtest_runs_the_phase7_engine(full: ServiceContainer) -> None:
    sub = full.backtests.submit(_bt(), OWNER)
    assert sub.value is not None and sub.status in (ContractStatus.OK, ContractStatus.PARTIAL)
    got = full.backtests.get(sub.value["run_id"], OWNER)
    assert got.value is not None and got.value["equity"] and got.value["metrics"]["trades"] >= 0
    assert got.value["parameters"]["strategy"]["allow_unverified"] is False
    assert all(d["value"] is None or d["value"] <= 0 for d in got.value["drawdown"])
    with pytest.raises(NotFoundError):
        full.backtests.get("nope", OWNER)


def test_backtest_invalid_input() -> None:
    s = services()
    bad = s.backtests.submit(_bt(strategy=StrategyRequest("Z", "1", (), None)), OWNER)
    assert bad.status is ContractStatus.INVALID_INPUT and bad.value is None and bad.errors
    rev = s.backtests.submit(_bt(start=date(2023, 1, 3), end=date(2022, 1, 3)), OWNER)
    assert rev.status is ContractStatus.INVALID_INPUT


# ---- is_final from the trading calendar (RR-06)


def _daily(d: date, close: float = 10.0) -> StoredBar:
    s = CAL.session(d)
    assert s is not None
    return StoredBar(s.regular_open, close, close, close, close, 1e5)


def test_daily_bar_is_final_only_after_its_session_close() -> None:
    d = date(2026, 11, 13)
    s = CAL.session(d)
    assert s is not None
    series = BarSeries(1, Interval.D1, (_daily(d),), LABEL)
    for at, final in (
        (s.regular_open + timedelta(hours=1), False),
        (s.regular_close - timedelta(seconds=1), False),
        (s.regular_close, True),
        (s.regular_close + timedelta(hours=3), True),
    ):
        pit = visible_bars(series, at, CAL)
        assert len(pit) == 1 and pit[0].is_final is final, at
        if final:
            assert pit[0].known_at == s.regular_close
        pts = to_price_points(series, at, CAL)
        assert pts[0].is_final is final


def test_early_close_and_weekly_and_off_session_bars() -> None:
    early = date(2026, 11, 27)  # the day after Thanksgiving closes early
    s = CAL.session(early)
    assert s is not None and s.is_early_close
    assert period_close(Interval.D1, s.regular_open, CAL) == s.regular_close
    week = CAL.session(date(2026, 11, 9))
    assert week is not None
    end = period_close(Interval.W1, week.regular_open, CAL)
    friday = CAL.session(date(2026, 11, 13))
    assert friday is not None and end == friday.regular_close
    saturday = datetime(2026, 11, 14, 15, 0, tzinfo=DECISION_TIME.tzinfo)
    off = BarSeries(1, Interval.D1, (StoredBar(saturday, 1, 1, 1, 1),), LABEL)
    assert final_bars(off, saturday + timedelta(days=3), CAL) == []  # never final (fail closed)


def test_future_and_later_known_bars_are_invisible() -> None:
    d = date(2026, 11, 12)
    s = CAL.session(d)
    assert s is not None
    later = replace(_daily(d), known_at=s.regular_close + timedelta(days=2))
    series = BarSeries(1, Interval.D1, (later, _daily(date(2026, 11, 13))), LABEL)
    at = s.regular_close + timedelta(hours=1)
    assert visible_bars(series, at, CAL) == []
    naive = BarSeries(
        1,
        Interval.D1,
        (StoredBar(datetime(2026, 11, 12, 14, 30), 1, 1, 1, 1),),  # noqa: DTZ001
        LABEL,
    )
    assert visible_bars(naive, at, CAL) == []


def test_open_bar_is_flagged_by_phase8_not_used_as_close() -> None:
    d = date(2026, 11, 13)
    s = CAL.session(d)
    assert s is not None
    days = [x.session_date for x in CAL.sessions(date(2026, 9, 1), d)]
    bars = tuple(_daily(x, 10.0 + i * 0.01) for i, x in enumerate(days))
    from pqp.services.repositories import (
        InMemoryHoldingsRepository,
        InMemoryInstrumentRepository,
        InMemoryPriceBarRepository,
        InstrumentRecord,
    )

    repos = Repositories(
        instruments=InMemoryInstrumentRepository([InstrumentRecord(1, "ZZ")]),
        prices=InMemoryPriceBarRepository([BarSeries(1, Interval.D1, bars, LABEL)]),
        holdings=InMemoryHoldingsRepository(),
    )
    at = s.regular_open + timedelta(hours=2)  # the 13th is still trading
    r = services(repos, at).portfolio.analyse(
        AnalysisRequest("USD", 0.0, (HoldingRecord(1, "ZZ", 1.0),))
    )
    assert r.value is not None
    pos = r.value["positions"][0]
    assert pos["price"] == pytest.approx(bars[-2].close)  # the previous session's close
    assert any(f.startswith("NOT_FINAL_BAR_IGNORED") for f in pos["flags"])


# ---- pagination ----------------------------------------------------------------------------------


def test_pagination_roundtrip_and_invalid_cursors() -> None:
    items = list(range(7))
    out, seen, cursor = [], 0, None
    while True:
        chunk, info = paginate(items, PageRequest(3, cursor))
        out += chunk
        seen += 1
        cursor = info.next_cursor
        if cursor is None:
            break
    assert out == items and seen == 3
    assert decode_cursor(encode_cursor(5)) == 5
    for bad in ("x", "!!!", encode_cursor(99), "cHFwMTotMQ"):
        with pytest.raises(InvalidRequestError):
            paginate(items, PageRequest(3, bad))
    for limit in (0, 201, True):
        with pytest.raises(InvalidRequestError):
            PageRequest(limit)


# ---- reports & scheduler


def test_reports_fingerprint_is_sha256_of_canonical_content(full: ServiceContainer) -> None:
    from pqp.services.reports import fingerprint

    r = full.reports.create("valuation", "1", OWNER)
    assert r.value is not None
    rep = full.reports.get(r.value["id"], OWNER)
    assert rep.value is not None
    assert rep.value["fingerprint"] == fingerprint(rep.value["content"])
    assert len(rep.value["fingerprint"]) == 64
    assert rep.value["status"] != "OK"  # the UNVERIFIED valuation is never upgraded
    with pytest.raises(InvalidRequestError):
        full.reports.create("research", "not-a-number", OWNER)
    with pytest.raises(NotFoundError):
        full.reports.get("missing", OWNER)


def test_report_repository_is_append_only() -> None:
    repo = InMemoryReportRepository()
    rec = ReportRecord("a", "risk", "portfolio", DECISION_TIME, "OK", "f", {})
    repo.add(rec)
    with pytest.raises(ValueError, match="append-only"):
        repo.add(rec)


def test_local_scheduler_states_and_failure_reason() -> None:
    from pqp.services.repositories import InMemoryJobRepository

    calls: list[str] = []

    def ok(params: object, owner_id: str) -> JobOutcome:
        calls.append("ok")
        return JobOutcome("report-1", "PARTIAL", "UNVERIFIED")

    def boom(params: object, owner_id: str) -> JobOutcome:
        raise RuntimeError("synthetic failure with internal detail")

    def controlled(params: object, owner_id: str) -> JobOutcome:
        raise NotFoundError("watchlist", "zz")

    sch = LocalScheduler(
        InMemoryJobRepository(),
        {"ok": ok, "boom": boom, "controlled": controlled},
        lambda: DECISION_TIME,
    )
    job = sch.submit("ok", {}, OWNER)
    assert job.state == QUEUED and calls == []
    done = sch.run(job.id, OWNER)
    assert done.state == SUCCEEDED and done.report_id == "report-1" and done.finished_at
    assert sch.run(job.id, OWNER).state == SUCCEEDED and calls == ["ok"]  # not run twice
    assert done.result_status == "PARTIAL" and done.result_trust == "UNVERIFIED"
    failed = sch.run(sch.submit("boom", {}, OWNER).id, OWNER)
    assert failed.state == FAILED and failed.error == "internal error"  # P2-12: no raw text
    assert sch.run(sch.submit("controlled", {}, OWNER).id, OWNER).error == "watchlist zz not found"
    assert len(sch.list(OWNER)) == 3


def test_watchlist_job_creates_a_report(full: ServiceContainer) -> None:
    r = full.jobs.watchlist_analysis("pair", OWNER)
    assert r.value is not None and r.value["state"] == SUCCEEDED and r.value["report_id"]
    rep = full.reports.get(r.value["report_id"], OWNER)
    assert rep.value is not None and rep.value["subject"] == "watchlist:pair"
    bad = full.jobs.watchlist_analysis("missing", OWNER)
    assert bad.value is not None and bad.value["state"] == FAILED
    assert "not found" in (bad.value["error"] or "")


def test_as_of_must_be_aware(full: ServiceContainer) -> None:
    with pytest.raises(InvalidRequestError):
        full.instruments.detail(1, datetime(2026, 11, 13, 22))  # noqa: DTZ001
