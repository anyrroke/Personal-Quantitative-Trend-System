# 模块复用清单

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW
- 原则：已有引擎的算法**一律不改、不重写**；Phase 11 只读取它们的结果，或调用它们的纯函数。

| 现有模块 | 复用方式 | 新代码中的位置 |
|---|---|---|
| `pqp.portfolio`（Phase 8，`portfolio-v1`） | **保留不动**，原接口和页面照常可用。Phase 11 借用它的做法（FISTA 安全步长、ERC 坐标下降、"不能算就是 None"），但它只支持做多、单币种、无行业约束，所以新引擎另建 | `portfolio_risk.optimize`、`portfolio_risk.budget` |
| `pqp.riskmodel.linalg` | 直接调用：高斯消元、Jacobi 特征分解 | `covariance`、`factors`、`stress`、`optimize` |
| `pqp.riskmodel.pca_model` | 直接调用：统计因子 PCA | `factors` |
| `pqp.riskmodel.etf_model` | 复用历史情景日期（2008、2018Q4、2020、2022）和"只用共同交易日"规则 | `stress`（HISTORICAL） |
| `pqp.options_intel.bs` | Black-Scholes 价格 / Greeks / 隐含波动，用于期权全量重定价；无供应商 Greeks 时由 IV 计算（标记 MODEL_FROM_IV） | `options_risk`、`risk`、`stress` |
| `pqp.services.otm` + Cboe 期权链 | 期权持仓的合约行情、供应商 Greeks、IV（`otm_quote`） | `services.portfolio_risk` |
| `pqp.services.edge`（期权一页通） | IV / RV、25-delta 风险逆转，作为期权动量的备用输入 | `coordination.signals`（OPTIONS） |
| `pqp.services.live.options_underlying` | 认购 / 认沽量、偏度等期权情绪（需要数据中心运行；没有就 UNKNOWN） | `coordination.signals`（OPTIONS） |
| `pqp.services.valuation.symbol_valuation` | DCF 三情景、安全边际 | `coordination.signals`（DCF） |
| `pqp.strategies.cta` + `CtaService` | CTA 趋势、方向、市场状态、ATR / 波动仓位、1d/4h/1h/30m/15m 多周期分数——**全部直接使用 CTA 已算好的结果**；仓位直接用 CTA 自己的 `position_sizing` | `coordination.signals`（CTA、MTF_*）、`coordination.sizing` |
| `pqp.market_data.cta_live.daily` | Yahoo 日线（拆股 + 分红复权），与 CTA 相同 | `services.portfolio_risk.PriceCache` |
| `pqp.services.result.ServiceResult` / `envelope()` | 统一的状态、可信度、来源、标记 | 两个服务、两个路由 |
| 前端 `useResource` / `useMutation` / `ResourceView` / `tr()` | 统一的加载、错误、双语 | 两个页面 |

## 没有复用、需要说明的

- `pqp.intelligence.mtf`（Phase 5 多周期，5m/15m/1h/1d/1w）只读正式库 K 线，运行时没有数据，所以本阶段多周期以 CTA 的多周期结果为准，两者不混用。
- 正式库的 `load_bars` 没有使用：组合风险的价格和 CTA 一样来自 Yahoo 实时下载（登记为 P11-I1）。
