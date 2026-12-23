# Phase 11 组合风险、优化与策略协调：现状检查、复用清单、数据契约和实施计划

- 状态: **IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW**（2026-12-23）；14 项交付报告在 `phase11-reports/`
- 需求原文: `phase11-portfolio-risk-requirements.md`

## 1. 开发前检查（2026-12-23）

| 检查项 | 结果 |
|---|---|
| 项目路径 | `~/Downloads/PersonalQuantPlatform`（`~/PersonalQuantPlatform` 是旧骨架，不用） |
| Git 工作区 | `main` @ `7df12bb`，干净（CTA-1 已推送） |
| 测试现状 | 后端 2963 + CTA 依赖测试 1 项通过；前端 230 通过；mypy 363 文件无问题 |
| CLAUDE.md 约束 | 纯计算模块只依赖标准库和 `pqp.core`；业务代码不导入供应商 SDK；不硬编码监控列表；策略和回测应通过 `load_bars` 取正式库数据（CTA-1 已登记例外 CTA1-I1） |
| 数据库 | 本阶段**不改 schema、不迁移、不写正式库**；组合数据保存在内存，或用户配置的本机 JSON 目录（同 OTM 历史的做法） |
| 第三方库 | 没有 scipy；numpy 只是 pandas 的间接依赖、现有计算模块都不用。本阶段沿用纯 Python（`pqp.riskmodel.linalg`），资产数 ≤ 60 时足够快 |

## 2. 现有模块复用清单

| 现有模块 | 能力 | Phase 11 怎么用 |
|---|---|---|
| `pqp.portfolio`（Phase 8，`portfolio-v1`） | 只做多的持仓快照（PIT）、波动 / 回撤 / 相关 / 集中度 / 流动性、限额 R0–R4、等权 / 逆波动 / ERC / 最小方差（FISTA + 安全步长）、ATR 止损和仓位 | **保留不动**，原接口和页面照常工作。Phase 11 复用它的方法（FISTA 安全步长、ERC 坐标下降、"不能算就是 None"规则）；它只支持做多、单币种、无行业约束，不够用，所以新引擎另建，不替换 |
| `pqp.riskmodel.linalg` | 高斯消元、协方差、Jacobi 特征分解 | 直接复用（协方差稳定性检查、PCA、回归） |
| `pqp.riskmodel.etf_model` | 17 个 ETF 因子模型 + 4 个历史情景 | 复用历史情景的日期（2008、2018Q4、2020、2022）和"只用共同交易日"的对齐规则 |
| `pqp.riskmodel.pca_model` | 统计因子 PCA | Factor Risk 的 PCA 部分直接调用 |
| `pqp.options_intel.bs` | Black-Scholes 价格、Greeks、隐含波动 | 期权全量重定价、没有供应商 Greeks 时由 IV 计算（标为 MODEL_FROM_IV） |
| `pqp.services.otm` / Cboe 链 | 合约行情、供应商 Greeks、IV | 期权持仓取数 |
| `pqp.services.edge`（期权一页通） | IV30、RV20/60、IV/RV、IV Rank / Percentile | Options Momentum 信号输入 |
| `pqp.services.live.options_underlying` | 每个标的的认购 / 认沽量、OI、GEX、偏度（需要数据中心运行） | Options Momentum 输入；没有就 UNKNOWN |
| `pqp.services.valuation.symbol_valuation` | DCF 三情景、安全边际、华尔街中位数 street-v1 | Fundamental / DCF 信号输入 |
| `pqp.strategies.cta` + `CtaService` | 趋势分、方向、五族、市场状态、ATR / 波动、仓位、1d/4h/1h/30m/15m 多周期结果 | CTA 信号和多周期信号**都直接用它算好的结果**，不另写趋势算法 |
| `pqp.market_data.cta_live.daily` | Yahoo 日线（复权） | 组合风险的价格来源（与 CTA 相同，同样不是 `load_bars`，登记为例外） |

`pqp.intelligence.mtf`（Phase 5 多周期，5m/15m/1h/1d/1w）只读正式库 K 线，运行时没有数据；本阶段的多周期以 CTA 的多周期结果为准，在报告里说明两者关系，不混用。

## 3. 分层和依赖（禁止循环）

```
Layer 1 独立策略引擎     strategies.cta · options_intel/options_edge · valuation   （已有，不改）
Layer 2 信号适配器       coordination.signals        只读 Layer 1 的结果（dict），保留原始输出
Layer 3 组合风险引擎     portfolio_risk.*            只依赖标准库 + riskmodel.linalg + options_intel.bs
                                                      不导入 coordination、strategies（有架构测试）
Layer 4 策略协调         coordination.consensus / conflicts / sizing / coordinate
                                                      依赖 Layer 2 + Layer 3
Layer 5 优化和 What-if   portfolio_risk.optimize / budget / whatif；coordination.simulate
Layer 6 服务、接口、页面  services.portfolio_risk · services.coordination · api/routers · web
```

## 4. 数据契约（全部是冻结 dataclass，输出为 JSON）

- `Position(symbol, kind STOCK|ETF|OPTION|CASH, quantity 带符号, currency, cost_basis, multiplier, option: OptionSpec|None)`；`OptionSpec(underlying, right C|P, strike, expiry, multiplier)`。
- `Portfolio(id, name, kind ACTUAL|MANUAL|PAPER|MODEL|WHAT_IF, base_currency, positions, cash{ccy: amount}, transactions, allow_short, created_at, version)`。`WHAT_IF` 永远是副本，不能保存成其他类型。
- `MarketData(closes{sym: {date: adj_close}}, fx{ccy: rate}, as_of, sources)`：只用 `date <= as_of` 的数据。
- `Taxonomy`：每个代码的 sector / industry / country / asset_class / style / themes[] / currency，带 `source, version, updated`（`config/portfolio_taxonomy.yaml`）。
- `RiskReport`：每个指标 `{value, status, formula, inputs}`；整体带 `model_version, config_version, data_version(输入指纹), computed_at, data_as_of, quality{status, flags}`。
- `Signal`（11.2）：`instrument, strategy, direction(STRONG_BULLISH…UNKNOWN), strength, model_score(没有就 None), horizon(INTRADAY|SHORT|MEDIUM|LONG), data_ts, valid_until, model_version, input_version, validity(VALID|STALE|UNKNOWN), risk_context, explanation, raw`。
- `Coordination`：每个代码的 `consensus`、`conflicts[]`、`risk_check`、`sizing`、`decision`、`trace{signal_ids, risk_report_id}`。

## 5. 新增 / 修改清单（计划；实际清单见 `phase11-reports/02-files-changed.md`）

- 新增 `src/pqp/portfolio_risk/`：`config, book, taxonomy, data, covariance, risk, exposure, stress, factors, budget, optimize, options_risk, whatif, regime`。
- 新增 `src/pqp/coordination/`：`signals, consensus, conflicts, sizing, coordinate, simulate`。
- 新增服务 `services/portfolio_risk.py`、`services/coordination.py`；接口 `api/routers/portfolio_risk.py`、`api/routers/coordination.py`；配置 `config/portfolio_taxonomy.yaml`、`config/portfolio_risk.yaml`（预算、情景、Regime 映射、示例模型组合）。
- 前端：`PortfolioRiskPage`（12 个板块）、`StrategyCoordinationPage`（12 个板块）。
- 修改（只追加）：`container.py`、`app.py`、`App.tsx`、`flags.ts`、`styles.css`、`test_layering.py`、OpenAPI 快照。

## 6. 实施顺序

1. Layer 3 基础：数据对齐 → 协方差（样本、Ledoit-Wolf、稳定性）→ 风险指标 → 暴露 → 压力 → 因子 → 预算 → 优化 → 期权 → What-if → Regime 映射。每一步配手算测试。
2. Layer 2/4：信号适配 → 共识 → 冲突 → 仓位 → 协调 → 策略 What-if；情景 A–I 测试。
3. 服务和接口 → 两个页面 → 浏览器实测 → 性能 / 安全边界测试 → 14 项交付报告。

## 7. 实施结果（2026-12-23）

- 按第 6 节顺序完成；与计划不同之处：
  - 分类没有单独的 `taxonomy` 模块，放在 `exposure.Taxonomy` 中；协同多了 `regime_map`、`config` 两个模块。
  - 服务层增加专用计算线程池和 6 秒请求时限（冷启动超时，P11-I5）。
  - 只做多组合里 CTA 的做空目标按 0% 处理（P11-I6，浏览器实测发现）。
- 测试：Phase 11 后端 75 项、前端 15 项；全量回归见 `phase11-reports/14-reproduction-commands.md`。
- 未解决问题：`issue-register.md` 的 P11 一节。
