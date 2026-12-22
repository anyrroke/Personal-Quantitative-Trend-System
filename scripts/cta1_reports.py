# ruff: noqa: RUF001, E501  (Chinese report text: full-width punctuation and long table rows)
"""CTA-1 data-driven reports (backtesting, parameter sensitivity, data quality, risk management).

Read-only: fetches daily history on demand from Yahoo (delayed, split + dividend adjusted) through
pqp.market_data.cta_live, computes in memory with pqp.strategies.cta, and writes Markdown + one
JSON result file under docs/project/cta1-reports/. No database, no broker, no orders.

    uv run --offline python scripts/cta1_reports.py            # full pool, since 2008
    uv run --offline python scripts/cta1_reports.py --quick    # no walk-forward / sensitivity

These are real-data simulations with model costs; they are NOT "formal" back-tests on admitted
database bars (CLAUDE.md 5.1 load_bars) - every report says so.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import sys
import time
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pqp.market_data import cta_live
from pqp.services.cta import build_bundle, jsonable, load_universe
from pqp.strategies.cta import backtest, ensemble, portfolio_risk, reporting, walk_forward
from pqp.strategies.cta.config import CtaConfig
from pqp.strategies.cta.position_sizing import adv_dollars, size

OUT = Path(__file__).resolve().parents[1] / "docs" / "project" / "cta1-reports"
START = date(2008, 1, 1)
KEYS = [
    ("cagr", "年化收益 CAGR", "pct"),
    ("sharpe", "夏普", "num"),
    ("sortino", "索提诺", "num"),
    ("calmar", "卡玛", "num"),
    ("max_drawdown", "最大回撤", "pct"),
    ("volatility", "年化波动", "pct"),
    ("win_rate", "胜率", "pct"),
    ("profit_factor", "盈亏比", "num"),
    ("avg_holding_sessions", "平均持仓（交易日）", "num"),
    ("turnover", "年换手", "num"),
    ("exposure", "平均敞口", "pct"),
    ("time_in_market", "在场时间", "pct"),
    ("trades", "交易次数", "int"),
    ("costs_paid", "成本合计（美元）", "int"),
]
MODE_ZH = {
    "ensemble": "CTA 综合",
    "momentum": "仅动量",
    "moving_average": "仅均线",
    "breakout": "仅突破",
    "vol_trend": "仅波动调整趋势",
    "buy_hold": "买入持有（等权）",
    "sma_cross": "现有趋势规则 SMA50>SMA200",
}


def f(v: Any, kind: str) -> str:
    if v is None or (isinstance(v, float) and v != v):
        return "—"
    if kind == "pct":
        return f"{v * 100:.1f}%"
    if kind == "int":
        return f"{v:,.0f}"
    return f"{v:.2f}"


def table(head: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out) + "\n"


def header(title: str, cfg: CtaConfig, meta: dict[str, Any]) -> str:
    lines = [
        f"# {title}",
        "",
        "- 状态: IMPLEMENTED / TESTED / PENDING REVIEW（最终验收由用户决定）",
        f"- 生成时间: {meta['generated_at']}（脚本 `scripts/cta1_reports.py`，可重跑复现）",
        f"- 参数: `{cfg.record()['version']}`，参数哈希 `{cfg.params_hash()}`；"
        f"回测引擎 `{backtest.VERSION}`；观察池 `{meta['universe_version']}`",
        "- 数据: Yahoo 日线（延迟，拆股 + 分红复权），按需读取，**不是**正式库里经准入的 K 线"
        "（CLAUDE.md 5.1 的 `load_bars`）；只读，不写数据库",
        "- 这是用真实历史行情做的模拟（成本、滑点、冲击是模型假设），不是测试用的合成数据",
        "",
    ]
    return "\n".join(lines) + "\n"


async def fetch(symbols: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    sem = asyncio.Semaphore(4)

    async def one(s: str) -> tuple[str, dict[str, Any]]:
        async with sem:
            return s, await cta_live.load_symbol(s, now, years=20, intraday_too=True)

    return dict(await asyncio.gather(*(one(s) for s in symbols)))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--from-json", action="store_true", help="re-render the Markdown only")
    args = ap.parse_args()
    if args.from_json:
        r = json.loads((OUT / "data" / "cta1-results.json").read_text(encoding="utf-8"))
        write_reports(r, CtaConfig(), r["meta"], r["per_symbol"])
        return 0
    t0 = time.time()
    now = datetime.now(UTC)
    uni = load_universe()
    cfg = CtaConfig().with_(universe=uni.symbols)
    meta = {
        "generated_at": now.strftime("%Y-%m-%d %H:%M UTC"),
        "universe_version": uni.version,
        "python": platform.python_version(),
    }
    print(f"fetching {len(uni.symbols)} symbols ...", flush=True)
    raw = asyncio.run(fetch(list(uni.symbols), now))
    bundles = {s: build_bundle(s, r, cfg) for s, r in raw.items()}
    ok = {s: b for s, b in bundles.items() if "error" not in b}
    failed = {s: b for s, b in bundles.items() if "error" in b}
    print(f"fetched in {time.time() - t0:.0f}s; ok {len(ok)} failed {len(failed)}", flush=True)
    series = {s: b["series"] for s, b in ok.items()}
    blocks = {s: b["blocks"] for s, b in ok.items()}
    results: dict[str, Any] = {"meta": meta, "config": cfg.record(), "failed": {
        s: b.get("detail") for s, b in failed.items()}}  # fmt: skip

    # ---- portfolio back-test: every mode on the whole pool --------------------------------
    runner = walk_forward.Runner(series)
    outs = {m: runner.run(cfg, m, START) for m in backtest.MODES}
    bh_vol = outs["buy_hold"].metrics.volatility if outs["buy_hold"].metrics else None
    summ = {m: {**o.summary(), "vol_matched": reporting.vol_matched(o.equity, bh_vol)}
            for m, o in outs.items()}  # fmt: skip
    results["portfolio"] = summ
    print(f"portfolio modes done {time.time() - t0:.0f}s", flush=True)

    # ---- per symbol: ensemble vs buy & hold vs the existing trend rule ---------------------
    per: dict[str, Any] = {}
    for s in series:
        one = {s: series[s]}
        bl = {s: blocks[s]}
        per[s] = {
            m: backtest.run(one, cfg, m, start=START, blocks=bl).summary()
            for m in ("ensemble", "buy_hold", "sma_cross")
        }
        for m in per[s]:
            per[s][m]["vol_matched"] = reporting.vol_matched(
                backtest.run(one, cfg, m, start=START, blocks=bl).equity,
                per[s]["buy_hold"]["volatility"],
            )
    results["per_symbol"] = per
    print(f"per-symbol done {time.time() - t0:.0f}s", flush=True)

    days = outs["ensemble"].days
    if not args.quick and days:
        results["walk_forward"] = walk_forward.walk_forward(
            runner, cfg, walk_forward.DEFAULT_GRID, days[0], days[-1]
        )
        print(f"walk-forward done {time.time() - t0:.0f}s", flush=True)
        results["sensitivity"] = walk_forward.sensitivity(
            runner, cfg, walk_forward.DEFAULT_GRID, START, None,
            summ["buy_hold"]["max_drawdown"],
        )  # fmt: skip
        print(f"sensitivity done {time.time() - t0:.0f}s", flush=True)

    # ---- current signals, sizing and portfolio risk ---------------------------------------
    rows, holdings = [], []
    equity = cfg.initial_equity
    for s, b in ok.items():
        ser, blk = b["series"], b["blocks"]
        t = len(ser) - 1
        snap = ensemble.snapshot(ser, blk, cfg, t, b["mtf"])
        vb = blk["vol"]
        sz = size(equity, ser.closes[t], vb["atr"][t], vb["sizing_vol"][t], snap["composite"],
                  snap["regime"], adv_dollars(ser.closes, ser.volumes, cfg.adv_window, t), cfg)  # fmt: skip
        rets = {(ser.bars[i].day or ser.bars[i].ts.date()): ser.closes[i] / ser.closes[i - 1] - 1
                for i in range(max(1, t - 260), t + 1)}  # fmt: skip
        holdings.append(portfolio_risk.Holding(
            s, sz.weight, uni.sector(s), sz.components.get("stop_distance_pct"), rets,
            s in uni.indexes))  # fmt: skip
        rows.append({"symbol": s, "date": str(ser.bars[t].day), "trend_score": snap["trend_score"],
                     "direction": snap["direction"], "regime": snap["regime"],
                     "confidence": snap["confidence"], "weight": sz.weight,
                     "binding": sz.binding, "status": snap["status"]})  # fmt: skip
    risk = portfolio_risk.assess(holdings, cfg, equity_curve=outs["ensemble"].equity[-252:])
    results["current"] = {"rows": rows, "risk": risk}
    results["data_quality"] = {
        s: {"quality": b["quality"], "flags": b["flags"], "errors": b["errors"],
            "mtf": [{k: r.get(k) for k in ("timeframe", "status", "bars")}
                    for r in b["mtf"]["timeframes"]]}
        for s, b in ok.items()
    }  # fmt: skip
    results["runtime_seconds"] = round(time.time() - t0, 1)

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "data").mkdir(exist_ok=True)
    (OUT / "data" / "cta1-results.json").write_text(
        json.dumps(jsonable(results), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    write_reports(results, cfg, meta, series)
    print(f"done in {results['runtime_seconds']}s -> {OUT}", flush=True)
    return 0


def write_reports(r: dict[str, Any], cfg: CtaConfig, meta: dict[str, Any],
                  series: dict[str, Any]) -> None:  # fmt: skip
    p = r["portfolio"]
    modes = list(backtest.MODES)
    span = (
        f"{p['ensemble']['start']} → {p['ensemble']['end']}（{p['ensemble']['sessions']} 个交易日）"
    )
    # 03 backtesting
    s = header("CTA-1 回测报告（Backtesting Report）", cfg, meta)
    s += "## 1. 设置\n\n"
    s += f"- 区间: {span}；观察池 {len(series)} 只，作为一个组合同时交易（上市较晚的股票在有 "
    s += f"{cfg.warmup} 个交易日历史后才参与）\n"
    s += "- 成交: 收盘出信号，**次日开盘**成交；止损跳空时按开盘价成交（跳空风险）\n"
    s += (
        f"- 成本: `{backtest.DEFAULT_COSTS.name}` 佣金 {backtest.DEFAULT_COSTS.commission_bps} bp，"
    )
    s += f"滑点 {backtest.DEFAULT_COSTS.slippage_bps} bp，半价差 {backtest.DEFAULT_COSTS.half_spread_bps} bp，"
    s += f"冲击系数 {backtest.DEFAULT_COSTS.impact_coeff}（平方根模型），单日最多成交量的 "
    s += f"{backtest.DEFAULT_COSTS.max_participation:.0%}；做空借券费年化 {cfg.short_borrow_bps} bp\n"
    s += "- 复权: 用 Yahoo 的分红 + 拆股复权收盘价换算 OHLC（总收益口径）\n"
    s += "- **幸存者偏差**: 观察池是今天仍在交易的股票，没有已退市股票，结果偏乐观\n\n"
    s += "## 2. 组合结果（全部策略同一口径）\n\n"
    s += table(
        ["指标", *[MODE_ZH[m] for m in modes]],
        [[zh, *[f(p[m].get(k), kind) for m in modes]] for k, zh, kind in KEYS],
    )
    s += "\n## 3. 同波动率对比\n\n"
    s += (
        "CTA 按风险预算定仓（单笔止损风险 0.5% 资金），平均敞口远低于满仓的买入持有，"
        "直接比年化收益不公平。下表把每条日收益序列按同一波动率（买入持有的波动率）缩放后"
        "再比较（最多 10 倍）。这只是对比口径，**不是**建议加杠杆。\n\n"
    )
    s += table(["策略", "缩放倍数", "年化（同波动）", "最大回撤（同波动）"],
               [[MODE_ZH[m], f(p[m]["vol_matched"]["k"], "num"), f(p[m]["vol_matched"]["cagr"], "pct"),
                 f(p[m]["vol_matched"]["max_drawdown"], "pct")] for m in modes])  # fmt: skip
    s += "\n## 4. 单只股票：CTA 综合 vs 买入持有 vs 现有趋势规则\n\n"
    rows = []
    for sym, d in r["per_symbol"].items():
        rows.append([sym, d["ensemble"]["start"] or "—",
                     f(d["ensemble"]["sharpe"], "num"), f(d["buy_hold"]["sharpe"], "num"),
                     f(d["sma_cross"]["sharpe"], "num"),
                     f(d["ensemble"]["max_drawdown"], "pct"), f(d["buy_hold"]["max_drawdown"], "pct"),
                     f(d["ensemble"]["vol_matched"]["cagr"], "pct") + ("*" if d["ensemble"]["vol_matched"]["capped"] else ""), f(d["buy_hold"]["cagr"], "pct")])  # fmt: skip
    s += table(["股票", "起", "CTA 夏普", "持有夏普", "SMA 规则夏普", "CTA 回撤", "持有回撤",
                "CTA 年化（同波动）", "持有年化"], rows)  # fmt: skip
    s += (
        "\n\\* 单只股票时 CTA 只用很小的仓位（年化波动约 1%），放大到买入持有的波动需要超过 10 倍，"
        "这里按 10 倍封顶，所以这一列**低估**了 CTA；单只股票请主要看夏普（与仓位大小无关）。"
        "CTA 本来就是多股票组合策略，第 2、3 节的组合结果才是主要口径。\n"
    )
    if "walk_forward" in r:
        wf = r["walk_forward"]
        s += "\n## 5. 走步样本外检验（3 年训练 / 1 年测试，滚动）\n\n"
        s += (f"每个窗口在训练期按（卡玛, 夏普）从 {len(walk_forward.grid_configs(cfg, walk_forward.DEFAULT_GRID))}"
              " 组参数中选最好的，再在紧接着的 1 年测试期运行；训练期和测试期不重叠。\n\n")  # fmt: skip
        s += table(["训练期", "测试期", "选中参数", "样本外夏普", "默认参数夏普", "样本外回撤"],
                   [[" → ".join(w["train"]), " → ".join(w["test"]),
                     ", ".join(f"{k}={v}" for k, v in w["chosen"].items()),
                     f(w["test_summary"]["sharpe"], "num"),
                     f(w["default_params_test_summary"]["sharpe"], "num"),
                     f(w["test_summary"]["max_drawdown"], "pct")] for w in wf["windows"]])  # fmt: skip
        s += f"\n- 拼接后的样本外：{json.dumps(wf.get('out_of_sample'), ensure_ascii=False)}\n"
        s += f"- 默认参数的同期样本外：{json.dumps(wf.get('out_of_sample_default_params'), ensure_ascii=False)}\n"
        s += f"- 参数选择稳定度：{f(wf['parameter_choice_stability'], 'pct')}\n"
    s += "\n## 6. 结论（如实）\n\n见 `../cta1-design.md` 第 5、6 节和最终交付说明；本报告只给数据，不做买卖建议。\n"
    (OUT / "03-backtesting-report.md").write_text(s, encoding="utf-8")

    # 04 sensitivity
    if "sensitivity" in r:
        sv = r["sensitivity"]
        s = header("CTA-1 参数敏感性报告（Parameter Sensitivity Report）", cfg, meta)
        s += f"规则：{sv['rule']}。结论：**{sv['stability']}**。\n\n"
        s += table(["参数", "夏普", "年化", "最大回撤", "卡玛", "交易次数"],
                   [[", ".join(f"{k}={v}" for k, v in pt["params"].items()), f(pt["sharpe"], "num"),
                     f(pt["cagr"], "pct"), f(pt["max_drawdown"], "pct"), f(pt["calmar"], "num"),
                     f(pt["trades"], "int")] for pt in sv["points"]])  # fmt: skip
        extra = {k: v for k, v in sv.items() if k not in ("points", "grid", "rule", "stability")}
        s += "\n汇总：\n\n```json\n" + json.dumps(extra, ensure_ascii=False, indent=1) + "\n```\n"
        (OUT / "04-parameter-sensitivity-report.md").write_text(s, encoding="utf-8")

    # 05 data quality
    s = header("CTA-1 数据质量报告（Data Quality Report）", cfg, meta)
    rows = []
    for sym, d in r["data_quality"].items():
        q = d["quality"].get("1d", {})
        tf = {x["timeframe"]: f"{x['status']}({x['bars']})" for x in d["mtf"]}
        h1 = d["quality"].get("1h", {}).get("sessions", {})
        rows.append([sym, str(q.get("first", ""))[:10], str(q.get("last", ""))[:10],
                     f(q.get("bars"), "int"), f(q.get("missing_sessions"), "int"),
                     f(q.get("dropped_invalid"), "int"), f(q.get("repaired_high_low"), "int"),
                     f(q.get("zero_volume_bars"), "int"),
                     "/".join(str(h1.get(k, 0)) for k in ("PRE", "REGULAR", "POST")),
                     tf.get("4h", "—"), tf.get("15m", "—"),
                     "; ".join(d["flags"]) or "—"])  # fmt: skip
    s += table(["股票", "日线起", "日线止", "根数", "缺交易日", "无效K线", "修复高低", "零成交",
                "1h 盘前/常规/盘后", "4h", "15m", "标记"], rows)  # fmt: skip
    if r["failed"]:
        s += "\n取数失败：\n\n" + "\n".join(f"- {k}: {v}" for k, v in r["failed"].items()) + "\n"
    s += ("\n说明：\n\n- 1h 历史约 730 天、15m 约 60 天（Yahoo 限制），所以多周期里的日内部分只看最近，"
          "回测只用日线。\n- 4h 由常规时段 1h 合成，30m 由常规时段 15m 合成；不完整的桶丢弃并计数。\n"
          "- 盘前盘后只用于削弱短线判断，不进入日线趋势。\n")  # fmt: skip
    (OUT / "05-data-quality-report.md").write_text(s, encoding="utf-8")

    # 06 risk management
    cur = r["current"]
    s = header("CTA-1 风险管理报告（Risk Management Report）", cfg, meta)
    s += "## 1. 规则\n\n"
    s += table(["项目", "设置"], [
        ["单笔止损风险", f"{cfg.risk_per_position:.2%} 资金，止损 = {cfg.stop_atr} × ATR({cfg.atr_window})"],
        ["单笔波动目标", f"{cfg.target_vol_per_position:.0%} 年化（波动下限 {cfg.vol_floor:.0%}，低波动不会无限放大仓位）"],
        ["单票上限", f"{cfg.max_single_weight:.0%}"],
        ["流动性上限", f"{cfg.max_adv_participation:.0%} × {cfg.adv_window} 日平均成交额"],
        ["组合总敞口 / 净敞口", f"{cfg.max_gross:.0%} / {cfg.max_net:.0%}"],
        ["板块上限", f"{cfg.max_sector_weight:.0%}"],
        ["组合热度上限", f"{cfg.max_heat:.0%}（各仓位止损风险之和）"],
        ["组合波动目标", f"{cfg.portfolio_target_vol:.0%}（只缩小，不放大）"],
        ["回撤警戒", f"{cfg.max_drawdown_alert:.0%}"],
        ["市场状态缩放", ", ".join(f"{k} {v}" for k, v in cfg.regime_scale)],
    ])  # fmt: skip
    s += "\n## 2. 当前模拟组合（按最新收盘，100 万模拟资金）\n\n"
    s += table(["股票", "日期", "趋势分", "方向", "状态", "置信度", "权重", "约束"],
               [[x["symbol"], x["date"], f(x["trend_score"], "num"), x["direction"], str(x["regime"]),
                 f(x["confidence"], "num"), f(x["weight"], "pct"), x["binding"]]
                for x in sorted(cur["rows"], key=lambda x: -(x["trend_score"] or 0))])  # fmt: skip
    rk = cur["risk"]
    s += "\n## 3. 组合风险\n\n"
    s += table(["指标", "数值"], [
        ["总敞口", f(rk["gross"], "pct")], ["净敞口", f(rk["net"], "pct")],
        ["最大单票", f(rk["max_weight"], "pct")], ["HHI", f(rk["hhi"], "num")],
        ["组合热度", f(rk["heat"], "pct")], ["组合年化波动", f(rk["portfolio_vol"], "pct")],
        ["波动目标缩放", f(rk["vol_target_scale"], "num")],
        ["近一年模拟回撤（当前/最大）",
         f"{f((rk.get('drawdown') or {}).get('current'), 'pct')} / {f((rk.get('drawdown') or {}).get('max'), 'pct')}"],
        ["越限", "; ".join(json.dumps(b, ensure_ascii=False) for b in rk["breaches"]) or "无"],
    ])  # fmt: skip
    s += "\n板块敞口：\n\n" + table(["板块", "总", "净"], [[k, f(v["gross"], "pct"), f(v["net"], "pct")]
                                               for k, v in rk["sectors"].items()])  # fmt: skip
    s += "\n风险贡献：\n\n" + table(["股票", "风险贡献"], [[k, f(v, "pct")] for k, v in
                                                     sorted(rk["risk_contribution"].items(), key=lambda x: -(x[1] or 0))])  # fmt: skip
    s += "\n全部是模拟仓位，不对应任何真实账户，平台不会下单。\n"
    (OUT / "06-risk-management-report.md").write_text(s, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
