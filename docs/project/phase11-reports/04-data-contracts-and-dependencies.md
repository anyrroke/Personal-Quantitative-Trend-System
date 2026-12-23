# 数据契约和模块依赖图

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW

## 1. 数据契约（冻结 dataclass，输出 JSON）

| 契约 | 字段 | 规则 |
|---|---|---|
| `Position` | symbol, asset_type STOCK/ETF/OPTION/CASH, quantity（带符号）, currency, cost_basis, multiplier, option | 期权必须带真实合约乘数；做空只在 `allow_short` 时允许 |
| `OptionSpec` | underlying, right C/P, strike, expiry, multiplier | |
| `Portfolio` | id, name, kind ACTUAL/MANUAL/PAPER/MODEL/WHAT_IF, base_currency, positions, cash, transactions, allow_short, version | WHAT_IF 永远是副本，不能保存成其他类型；MODEL 持仓没有成本价（未实现盈亏显示"—"，不编造 0） |
| `MarketData` | closes{代码: {日期: 复权收盘}}, fx, as_of, sources | 只用 `日期 <= as_of` 的数据 |
| `Taxonomy` | 每个代码的 sector / industry / country / asset_class / style / themes[] / currency + source, version, updated | 未分类的代码归入 UNCLASSIFIED，不猜 |
| `RiskReport` | 每个指标 `{value, status, formula, inputs, unit, reason}`；整体 `model_version, config_version, data_version(输入指纹), computed_at, data_as_of, sources, quality{status, flags}` | 算不出就是 `None` + 原因，不填 0 |
| `Signal` | instrument, strategy, direction（STRONG_BULLISH…UNKNOWN）, strength, model_score, horizon, data_ts, valid_until, model_version, validity（VALID/STALE/UNKNOWN/INVALID）, explanation, raw | `raw` 原样保留源引擎输出 |
| 协同结果 | 每个代码 consensus、conflicts[]（type, code, strategies, reason, severity, handling）、sizing（model / risk-allowed / suggested 权重 + explanation + binding_constraints）、trace | 建议仓位标记 SIMULATED_TARGET_WEIGHTS |
| 接口外壳 | `ServiceResult(status, value, trust, as_of, known_at, sources, flags, errors)` | OK + UNVERIFIED 自动降为 PARTIAL |

## 2. 模块依赖图

```
                    ┌────────────────────── web（两个页面） ──────────────────────┐
                    │                                                             │
             api/routers/portfolio_risk                       api/routers/coordination
                    │                                                             │
           services/portfolio_risk ◀──────────────────────── services/coordination
           │   PriceCache, store, compute, deadline           │   gather(): CtaService.rows,
           │                                                   │   live / edge, valuation
           ▼                                                   ▼
  portfolio_risk.engine ◀──── portfolio_risk.whatif     coordination.coordinate ── simulate
     │ book data covariance risk exposure                │ signals consensus conflicts
     │ stress factors budget optimize options_risk       │ regime_map sizing
     │ regime                                            │
     ▼                                                   └──────▶ portfolio_risk（只读调用）
  riskmodel.linalg / pca_model · options_intel.bs
```

- 箭头只向下；`portfolio_risk` 不知道 `coordination` 和任何策略存在（架构测试）。
- 服务层之间：`CoordinationService` 依赖 `PortfolioRiskService`（共享价格缓存和组合），反向没有依赖。
- 容器（`container.py`）把 `edge / otm / cta / live` 各创建一次，传给需要的服务。
