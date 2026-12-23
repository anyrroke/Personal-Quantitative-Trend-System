# 新增和修改文件清单

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW
- 工作区未提交、未推送（`main` @ `7df12bb` 之上）

## 1. 新增（后端）

| 文件 | 行数 | 内容 |
|---|---:|---|
| `src/pqp/portfolio_risk/__init__.py` | 11 | 包说明 |
| `src/pqp/portfolio_risk/common.py` | 111 | 状态、数据质量标记、指标记录、输入指纹 |
| `src/pqp/portfolio_risk/config.py` | 178 | 版本化配置对象（风险、预算、优化、情景、Regime） |
| `src/pqp/portfolio_risk/book.py` | 400 | Module 1：组合、持仓、交易、估值、NAV |
| `src/pqp/portfolio_risk/data.py` | 152 | 不含未来数据的收益对齐 |
| `src/pqp/portfolio_risk/covariance.py` | 167 | 样本 / EWMA / Ledoit-Wolf 协方差和稳定性检查 |
| `src/pqp/portfolio_risk/risk.py` | 292 | Module 3：波动、VaR/ES、贡献、回撤、集中度 |
| `src/pqp/portfolio_risk/exposure.py` | 163 | Module 2：多维暴露 |
| `src/pqp/portfolio_risk/stress.py` | 422 | Module 4：四种压力测试方法 |
| `src/pqp/portfolio_risk/factors.py` | 213 | Module 5：因子回归 + PCA |
| `src/pqp/portfolio_risk/budget.py` | 287 | Module 6：风险预算与调整建议 |
| `src/pqp/portfolio_risk/optimize.py` | 549 | Module 7：约束优化（6 种方法） |
| `src/pqp/portfolio_risk/options_risk.py` | 213 | Module 8：期权 Greeks 与情景 |
| `src/pqp/portfolio_risk/whatif.py` | 251 | Module 9：What-if 副本 |
| `src/pqp/portfolio_risk/regime.py` | 58 | 11.6 市场状态 → 风险限额映射 |
| `src/pqp/portfolio_risk/engine.py` | 332 | Module 1–8 编排 + 治理字段 |
| `src/pqp/coordination/__init__.py` | 10 | 包说明 |
| `src/pqp/coordination/config.py` | 75 | 协同参数（版本化） |
| `src/pqp/coordination/signals.py` | 269 | 11.2 四类信号适配器 |
| `src/pqp/coordination/consensus.py` | 133 | 11.3 多策略一致性 |
| `src/pqp/coordination/conflicts.py` | 120 | 11.7 冲突检测（A–E 类） |
| `src/pqp/coordination/regime_map.py` | 46 | 市场状态分类 |
| `src/pqp/coordination/sizing.py` | 245 | 11.4/11.5 风险调整仓位 |
| `src/pqp/coordination/coordinate.py` | 303 | 11.1 协同编排 |
| `src/pqp/coordination/simulate.py` | 161 | 11.9 策略到组合 What-if |
| `src/pqp/services/portfolio_risk.py` | 711 | 服务层：价格缓存、组合存储、请求时限、专用计算线程池 |
| `src/pqp/services/coordination.py` | 226 | 服务层：信号收集、协同 |
| `src/pqp/api/routers/portfolio_risk.py` | 153 | 7 个接口 |
| `src/pqp/api/routers/coordination.py` | 50 | 2 个接口 |
| `config/portfolio_risk.yaml` | 83 | 预算、优化、Regime 映射、协同参数、自定义情景、示例模型组合 |
| `config/portfolio_taxonomy.yaml` | 43 | 行业 / 主题 / 国家 / 风格分类（带来源和版本） |

## 2. 新增（前端）

| 文件 | 行数 | 内容 |
|---|---:|---|
| `web/src/api/portfolioRisk.ts` | 611 | 类型和接口调用（45 秒超时） |
| `web/src/components/RiskWidgets.tsx` | ~300 | 条形图、热力图、折线、表格、标签页、加载提示、轮询 / 超时重试 |
| `web/src/pages/PortfolioRiskPage.tsx` | ~1760 | 组合风险引擎页面 |
| `web/src/pages/StrategyCoordinationPage.tsx` | ~1540 | 策略协同页面 |

## 3. 新增（测试）

| 文件 | 测试数 |
|---|---:|
| `tests/unit/portfolio_risk/test_math_validation.py` | 15 |
| `tests/unit/portfolio_risk/test_engines.py` | 27 |
| `tests/unit/portfolio_risk/test_coordination.py` | 19 |
| `tests/unit/portfolio_risk/test_services_api.py` | 10 |
| `tests/unit/portfolio_risk/test_architecture.py` | 3 |
| `tests/unit/portfolio_risk/synthetic.py` | 固定种子的合成行情 |
| `web/tests/portfolioRisk.test.tsx` | 15 |
| `web/tests/fixtures/portfolio_risk.json` | 由真实服务端在合成数据上的输出生成 |

## 4. 修改（只追加，原功能不变）

| 文件 | 改动 |
|---|---|
| `src/pqp/services/container.py` | 新增 `portfolio_risk`、`coordination` 两个服务字段；`edge / otm / cta / live` 只创建一次并共享 |
| `src/pqp/services/cta.py` | 末尾追加 `CtaService.rows`（供协同读取 CTA 结果） |
| `src/pqp/api/app.py` | 注册两个新路由（+4 行） |
| `tests/unit/phase8/test_portfolio_architecture.py` | 包名改为精确匹配，避免把 `pqp.portfolio_risk` 当成 `pqp.portfolio` |
| `tests/unit/phase9/test_layering.py` | 分层表加入两个新包 |
| `tests/unit/phase9/openapi_snapshot.json` | 重新生成（新增 9 个接口） |
| `web/src/App.tsx` | 导航加入"组合风险引擎""策略协同"及路由 |
| `web/src/flags.ts` | 新标记的中英文说明 |
| `web/src/styles.css` | 追加 `.pr-*` 样式 |
| `docs/project/phase11-portfolio-risk-requirements.md` | 仅状态行（"尚未开始" → "开始开发"） |

没有删除或缩减任何现有模块。`.env` 未修改。
