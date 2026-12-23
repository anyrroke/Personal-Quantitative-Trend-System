"""11.4 Portfolio-risk-aware strategy coordination (`coordination-v1`).

Order of work (every opportunity passes the portfolio risk check FIRST):
  1. market regime from the benchmark's CTA result -> the user's limits adjusted by RegimeMap
  2. one covariance (Ledoit-Wolf, aligned closes, no look-ahead) over held + candidate symbols
  3. current risk: weights, risk contributions (asset / sector / theme), volatility, beta,
     VaR, concentration, budget utilization
  4. per instrument: normalized signals -> consensus -> conflicts (A, B, CONFIRMATION, C, E)
  5. sizing in a fixed order (CTA strength x confidence, then symbol): each accepted increase
     is added to the working book before the next is sized, so names in the same sector
     compete for the SAME remaining budget - four bullish semiconductors cannot each take the
     whole sector budget; limits that stop an increase raise conflict D
  6. adjustment plans with before / after: keep, risk-constrained strategy targets, the
     unconstrained targets (shown to explain the constraints, never recommended), bring
     breaches within limits; diversifiers = candidates whose small addition lowers volatility
  7. suggestions, each traced to its signal ids (strategy, data time, model version) and the
     risk checks / configuration hashes behind it
Research output and simulated allocations only: nothing is ordered and no holding changes."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from pqp.coordination import conflicts as cf
from pqp.coordination import consensus, regime_map
from pqp.coordination.config import CoordinationConfig
from pqp.coordination.signals import Signal
from pqp.coordination.sizing import RiskBook, correlation_to_book, size, worsened
from pqp.portfolio_risk import budget as bd
from pqp.portfolio_risk import covariance as cv
from pqp.portfolio_risk import regime as rg
from pqp.portfolio_risk.common import (
    INSUFFICIENT_DATA,
    NO_EXECUTION,
    OK,
    PARTIAL,
    fingerprint,
)
from pqp.portfolio_risk.config import DEFAULT_REGIME_MAP, BudgetConfig, RegimeMap, RiskConfig
from pqp.portfolio_risk.data import align
from pqp.portfolio_risk.exposure import Taxonomy

VERSION = "coordination-v1"


@dataclass(frozen=True)
class Inputs:
    weights: Mapping[str, float]  # current delta-equivalent weights (fraction of NAV)
    cash_weight: float
    closes: Mapping[str, Mapping[date, float]]
    as_of: date
    signals: Sequence[Signal]
    taxonomy: Taxonomy
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    risk_cfg: RiskConfig = field(default_factory=RiskConfig)
    regime_map: RegimeMap = DEFAULT_REGIME_MAP
    cfg: CoordinationConfig = field(default_factory=CoordinationConfig)
    benchmark_row: Mapping[str, Any] | None = None
    source_prices: Mapping[str, Mapping[str, float | None]] = field(default_factory=dict)
    max_drawdown: float | None = None
    regime_override: str | None = None  # what-if: "what if the regime were HIGH_VOLATILITY"
    allow_short: bool = False  # long-only books never get a negative suggested weight


def _betas(al: Any, bench: str) -> dict[str, float | None]:
    if bench not in al.returns:
        return {s: None for s in al.symbols}
    b = al.returns[bench]
    n = len(b)
    mb = sum(b) / n
    vb = sum((x - mb) ** 2 for x in b) / (n - 1)
    out: dict[str, float | None] = {}
    for s in al.symbols:
        r = al.returns[s]
        mr = sum(r) / n
        c = sum((x - mr) * (y - mb) for x, y in zip(r, b, strict=True)) / (n - 1)
        out[s] = c / vb if vb > 0 else None
    return out


def _cta_target(sigs: Sequence[Signal]) -> tuple[float | None, Signal | None]:
    cta = next((s for s in sigs if s.strategy == "CTA"), None)
    if cta is None or not cta.usable:
        return None, cta
    w = cta.risk_context.get("cta_target_weight")
    return (float(w) if isinstance(w, int | float) else None), cta


def _plan(name: str, desc: str, book: RiskBook, base_w: Mapping[str, float], base_c: float,
          w: Mapping[str, float], c: float, recommended: bool) -> dict[str, Any]:  # fmt: skip
    b, a = book.summary(base_w, base_c), book.summary(w, c)
    ca = book.checks(a)
    keys = ("volatility", "var_95_1d", "beta", "gross", "net", "cash")
    return {
        "name": name, "description": desc, "recommended": recommended,
        "weight_changes": {s: w.get(s, 0.0) - base_w.get(s, 0.0)
                           for s in sorted(set(w) | set(base_w))
                           if abs(w.get(s, 0.0) - base_w.get(s, 0.0)) > 1e-9},
        "before": {k: b[k] for k in keys} | {"sector_risk": b["sector_risk"]},
        "after": {k: a[k] for k in keys} | {"sector_risk": a["sector_risk"]},
        "difference": {k: (a[k] - b[k]) if a[k] is not None and b[k] is not None else None
                       for k in keys},
        "breaches_after": [x for x in ca if x["status"] == "BREACH"],
    }  # fmt: skip


def run(inp: Inputs, computed_at: datetime) -> dict[str, Any]:
    cfg = inp.cfg
    groups: dict[str, list[Signal]] = {}
    for s in inp.signals:
        groups.setdefault(s.instrument, []).append(s)
    # 1. regime
    reg = regime_map.classify(inp.benchmark_row, cfg)
    if inp.regime_override:
        reg = reg | {"regime": inp.regime_override, "override": True}
    held = [s for s, v in inp.weights.items() if abs(v) > 1e-12]
    universe = list(dict.fromkeys([*held, *groups]))
    bench = inp.risk_cfg.benchmark
    rc_ = inp.risk_cfg
    al = align(inp.closes, [*universe, bench], inp.as_of, rc_.window, rc_.min_obs, rc_.stale_days)
    syms = [s for s in universe if s in al.returns]
    betas = _betas(al, bench)
    reg_adj = rg.apply(reg["regime"], inp.budget, inp.regime_map,
                       {s: inp.weights.get(s, 0.0) for s in held}, betas)  # fmt: skip
    budget = reg_adj["budget"]
    base: dict[str, Any] = {
        "version": VERSION, "computed_at": computed_at, "data_as_of": inp.as_of,
        "regime": reg | {"limit_changes": reg_adj.get("limit_changes", []),
                         "checks": reg_adj.get("checks", []),
                         "stress_frequency": reg_adj.get("stress_frequency")},
        "no_execution": NO_EXECUTION,
    }  # fmt: skip
    if al.n < rc_.min_obs or not syms:
        return base | {"status": INSUFFICIENT_DATA,
                       "reason": f"{al.n} aligned observations (< {rc_.min_obs})",
                       "excluded": al.excluded}  # fmt: skip
    # 2. covariance
    est = cv.estimate([al.returns[s] for s in syms], rc_.estimator, rc_.ewma_lambda,
                      rc_.condition_warn)  # fmt: skip
    book = RiskBook(syms, est.matrix, betas, inp.taxonomy, budget, rc_.periods_per_year)
    w0 = {s: inp.weights.get(s, 0.0) for s in syms}
    unmodelled = {s: v for s, v in inp.weights.items() if s not in syms and abs(v) > 1e-12}
    c0 = inp.cash_weight
    cur = book.summary(w0, c0)
    cur_checks = book.checks(cur)
    fn = bd.risk_summary(est.matrix, syms, betas=betas, periods=rc_.periods_per_year)
    cur_eval = bd.evaluate(w0, c0, budget, fn, inp.taxonomy, inp.max_drawdown, "regime-adjusted")
    # 4. per instrument
    rows: dict[str, dict[str, Any]] = {}
    for sym, sigs in groups.items():
        cons = consensus.analyse(sigs)
        prices = dict(inp.source_prices.get(sym, {}))
        rows[sym] = {"symbol": sym, "sector": inp.taxonomy.of(sym).sector,
                     "themes": list(inp.taxonomy.of(sym).themes),
                     "signals": [s.as_dict() for s in sigs], "consensus": cons,
                     "conflicts": cf.detect(sym, sigs, cons, cfg, prices)}  # fmt: skip

    # 5. sizing order
    def key(sym: str) -> tuple[float, str]:
        _, cta = _cta_target(groups[sym])
        st = (cta.strength or 0.0) * (cta.confidence or 0.0) if cta and cta.sign > 0 else 0.0
        return (-st, sym)

    work, cash = dict(w0), c0
    for sym in sorted(groups, key=key):
        target, cta = _cta_target(groups[sym])
        raw_target = target
        if target is not None and target < 0 and not inp.allow_short:
            target = 0.0  # long-only: a CTA short target means "hold none", never a short
        codes = {c["code"]: c for c in rows[sym]["conflicts"]}
        scales: list[tuple[str, float]] = []
        if "B" in codes:
            scales.append(("timing conflict", cfg.timing_conflict_scale))
        if "CONFIRMATION" in codes:
            scales.append(("confirmation conflict", cfg.confirmation_conflict_scale))
        if "C" in codes:
            scales.append(
                (
                    "valuation conflict",
                    cfg.severe_valuation_scale
                    if codes["C"].get("severe")
                    else cfg.valuation_conflict_scale,
                )
            )
        if "A" in codes and target is not None and target > work.get(sym, 0.0):
            scales.append(("opportunity conflict", 0.0))
        sz = size(sym, target, work, cash, book, scales)
        if raw_target is not None and raw_target != target:
            sz["cta_raw_target_weight"] = raw_target
            sz["explanation"].insert(0, f"long-only portfolio: CTA short target {raw_target:.2%} "
                                        "is applied as 0% (no short positions)")  # fmt: skip
        sz["corr_to_book"] = correlation_to_book(book, work, sym)
        sz["cta_signal"] = cta.id if cta else None
        rows[sym]["sizing"] = sz
        if sz["status"] == "NO_NEW_RISK" or (
            sz["status"] == "INCREASE" and sz["binding_constraints"]
        ):
            reasons = [f"{b['object']} {b['metric']} {b['value']:.3f} vs limit {b['limit']:.3f}"
                       for b in sz["binding_constraints"]]  # fmt: skip
            rows[sym]["conflicts"].append(
                cf.portfolio_conflict(
                    sym, reasons or ["budget fully used"], sz["binding_constraints"]
                )
            )
        if reg["regime"] == "HIGH_VOLATILITY" and cta and cta.sign > 0:
            rows[sym]["conflicts"].append(cf.portfolio_conflict(
                sym, ["market regime HIGH_VOLATILITY: limits tightened, beta concentration "
                      "checked"], []))  # fmt: skip
        if sz["suggested_change"]:
            cash -= sz["suggested_change"]
            work[sym] = sz["suggested_weight"]
    # 6. plans
    targets = dict(w0)
    tcash = c0
    for sym, r in rows.items():
        t = r["sizing"].get("model_target_weight")
        if t is not None and sym in syms:
            tcash -= t - targets.get(sym, 0.0)
            targets[sym] = t
    fix_w, fix_c = dict(w0), c0
    fixes = []
    for c in cur_eval["checks"]:
        for p in c.get("proposals", []):
            if p.get("feasible") and p.get("weight_changes"):
                trial = {s: fix_w.get(s, 0.0) + p["weight_changes"].get(s, 0.0) for s in fix_w}
                freed = sum(fix_w.values()) - sum(trial.values())
                fix_w, fix_c = trial, fix_c + freed
                fixes.append(f"{c['object']} {c['metric']}: {p['action']}")
                break
    plans = [
        _plan("KEEP", "no change", book, w0, c0, w0, c0, False),
        _plan("RISK_CONSTRAINED_TARGETS",
              "strategy targets limited by every budget (sequential, see sizing)",
              book, w0, c0, work, cash, True),
        _plan("UNCONSTRAINED_TARGETS",
              "CTA targets without the portfolio check - shown to explain the constraints, "
              "not recommended", book, w0, c0, targets, tcash, False),
        _plan("RESTORE_LIMITS", "; ".join(fixes) or "no breach to fix", book, w0, c0, fix_w,
              fix_c, False),
    ]  # fmt: skip
    # diversifiers
    div = []
    pw = cfg.probe_weight
    for sym in syms:
        w = dict(w0)
        w[sym] = w.get(sym, 0.0) + pw
        a = book.summary(w, c0 - pw)
        bad = worsened(cur_checks, book.checks(a))
        div.append({"symbol": sym, "sector": inp.taxonomy.of(sym).sector,
                    "volatility_change_per_1pct": (a["volatility"] - cur["volatility"]) / pw
                    * 0.01, "corr_to_book": correlation_to_book(book, w0, sym),
                    "creates_breach": [f"{b['object']} {b['metric']}" for b in bad]})  # fmt: skip
    div.sort(key=lambda r: r["volatility_change_per_1pct"])
    # 7. suggestions with trace
    conf_rec = {"coordination": cfg.record()["hash"], "budget": budget.record()["hash"],
                "regime_map": inp.regime_map.version, "taxonomy": inp.taxonomy.version,
                "risk": rc_.record()["hash"]}  # fmt: skip
    suggestions = []
    for sym, r in sorted(rows.items()):
        sz = r["sizing"]
        sigs = groups[sym]
        suggestions.append({
            "symbol": sym, "action": sz["status"], "suggested_change": sz["suggested_change"],
            "suggested_weight": sz["suggested_weight"],
            "conflicts": sorted({c["type"] for c in r["conflicts"]}),
            "why": sz["explanation"],
            "trace": {"signals": [{"id": s.id, "direction": s.direction, "validity": s.validity,
                                   "data_time": s.data_time, "model_version": s.model_version,
                                   "input_version": s.input_version} for s in sigs],
                      "binding_constraints": sz.get("binding_constraints", []),
                      "config": conf_rec},
        })  # fmt: skip
    risk_adjustments = [{"object": c["object"], "metric": c["metric"], "current": c["current"],
                         "allowed": c["allowed"], "proposals": c["proposals"],
                         "contributors": c["contributors"]}
                        for c in cur_eval["checks"] if c["status"] == "BREACH"]  # fmt: skip
    statuses = [OK if not al.excluded and not unmodelled else PARTIAL]
    return base | {
        "status": statuses[0],
        "inputs_version": fingerprint(sorted(inp.weights.items()), inp.as_of,
                                      [s.input_version for s in inp.signals]),
        "covariance": {"estimator": est.method, "shrinkage": est.shrinkage,
                       "observations": al.n, "psd": est.psd, "flags": est.flags},
        "excluded": al.excluded, "unmodelled_positions": unmodelled,
        "current_risk": {"summary": {k: cur[k] for k in ("volatility", "var_95_1d", "beta",
                                                          "gross", "net", "cash")},
                         "risk_contribution": cur["risk_contribution"],
                         "sector_risk": cur["sector_risk"], "theme_exposure": cur["theme_exposure"],
                         "checks": cur_checks, "utilization": cur_eval["utilization"],
                         "breaches": cur_eval["breaches"]},
        "instruments": [rows[s] for s in sorted(rows)],
        "sizing_order": sorted(groups, key=key),
        "plans": plans,
        "diversifiers": div,
        "suggestions": suggestions,
        "risk_adjustments": risk_adjustments,
        "config": conf_rec,
        "note": "research output and simulated allocations; the risk engine never reads strategy "
                "signals; nothing is ordered",
    }  # fmt: skip
