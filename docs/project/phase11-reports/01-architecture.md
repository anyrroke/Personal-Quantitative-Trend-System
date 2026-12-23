# Phase 11 完整架构说明

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW
- 日期: 2026-12-23；只在本机运行；不改数据库、不迁移、不连券商、不下单

## 1. 一句话说明

Phase 11 新增两个互相独立的引擎和两个页面：

- **组合风险引擎**（`pqp.portfolio_risk`，`portfolio-risk-v1`）：对一个组合（模型、手工、模拟、实际持仓）计算估值、暴露、风险、压力测试、因子风险、风险预算、优化、期权风险和 What-if。**它不读取任何策略信号**，所以风险数值不会因为某个策略看多或看空而变化。
- **策略协同引擎**（`pqp.coordination`，`coordination-v1`）：把 CTA、多周期、期权动量、DCF 估值四类已有结果标准化，判断一致性和冲突，再交给组合风险引擎检查预算，最后给出**模拟**的建议仓位。不会下单，也不会改变已保存的组合。

## 2. 分层（禁止循环依赖，有架构测试）

```
Layer 1 独立策略引擎     strategies.cta · options_intel / edge · valuation        （已有，未改算法）
Layer 2 信号适配器       coordination.signals        只读 Layer 1 的结果，原始输出原样保留
Layer 3 组合风险引擎     portfolio_risk.*            只依赖标准库 + riskmodel.linalg/pca_model + options_intel.bs
Layer 4 策略协调         coordination.consensus / conflicts / regime_map / sizing / coordinate
Layer 5 优化和 What-if   portfolio_risk.optimize / budget / whatif；coordination.simulate
Layer 6 服务、接口、页面  services.portfolio_risk · services.coordination · api/routers · web
```

`tests/unit/portfolio_risk/test_architecture.py` 保证：Layer 3 不导入 `strategies`、`coordination`；两个新包都是纯计算（不导入网络、数据库、文件、券商库）；源码里没有下单 / 写库调用。

## 3. 运行时数据流

```
浏览器 ──GET /api/v1/portfolio-risk/report/{pid}──▶ PortfolioRiskService
                                                     ├─ PriceCache（Yahoo 日线 cta_live.daily，内存缓存）
                                                     ├─ otm_quote（期权持仓的合约行情，Cboe）
                                                     └─ compute 线程池 ▶ engine.build（纯计算）
浏览器 ──GET /api/v1/coordination/overview/{pid}──▶ CoordinationService
                                                     ├─ CtaService.rows（CTA + 1d/4h/1h/30m/15m）
                                                     ├─ live.options_underlying / edge.page（期权）
                                                     ├─ valuation.symbol_valuation（DCF）
                                                     ├─ PortfolioRiskService.market（同一价格缓存）
                                                     └─ compute 线程池 ▶ coordinate.run（纯计算）
```

- 取数异步并发；在等待时间（4 秒）内没到的数据返回 `*_COLLECTING` 标记，页面每 3 秒自动刷新。
- 每个请求另有 6 秒总时限，超时返回"仍在加载"，而不是 504；页面遇到 TIMEOUT 也会自动重试最多 4 次。
- 风险计算在专用的 2 线程池中运行，不会排在行情加载后面。

## 4. 组合存储

- 示例模型组合来自 `config/portfolio_risk.yaml`（`model-ai-tech`，类型 MODEL）。
- 用户在页面上新建的组合默认只在内存里；设置 `PQP_PORTFOLIO_RISK_DIR` 后，才写入该本机目录下的 JSON 文件（与 OTM 历史相同做法）。**不写 PostgreSQL，没有 schema 变更，没有迁移文件。**
- What-if 永远在副本（类型 WHAT_IF）上进行，原组合不变。

## 5. 接口

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/v1/portfolio-risk/config` | 版本化配置（预算、情景、Regime 映射） |
| GET / POST | `/api/v1/portfolio-risk/portfolios` | 列出 / 新建组合（POST 需登录 + CSRF 头） |
| GET | `/api/v1/portfolio-risk/report/{pid}` | 完整风险报告（12 个板块的数据） |
| POST | `/api/v1/portfolio-risk/whatif/{pid}` | 假设调整，返回前后对比 |
| POST | `/api/v1/portfolio-risk/stress/{pid}` | 自定义压力情景 |
| POST | `/api/v1/portfolio-risk/optimize/{pid}` | 约束优化（模拟目标权重） |
| GET | `/api/v1/coordination/overview/{pid}` | 策略协同总览（可选 symbols / detail / regime） |
| POST | `/api/v1/coordination/whatif/{pid}` | 策略到组合的假设模拟 |

## 6. 页面

- **组合风险引擎**（`#/portfolio-risk/{pid}`）：12 个必需板块 + 期权风险，共 13 个标签；可新建组合；从暴露 → 行业 → 资产 → 风险贡献 → 策略协同逐层下钻。
- **策略协同**（`#/coordination/{pid}/{代码}`）：12 个板块；按标的 / 行业 / 主题 / 策略 / 周期 / 风险等级筛选；单个代码的详情含信号追溯、冲突、仓位依据和一键 What-if。
