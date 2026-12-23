# 数据质量报告

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW

## 1. 治理字段（第七节要求，每个结果都有）

| 要求 | 字段 |
|---|---|
| Calculation Timestamp | `computed_at` |
| Data Timestamp | `data_as_of`（以及每个信号的 `data_ts`） |
| Data Source | `sources`（如 `cta-v1 (yahoo, delayed)`、`options (delayed)`、`valuation (SEC filings)`） |
| Model Version | `model_version`（`portfolio-risk-v1`、`coordination-v1` 及各子模块版本） |
| Configuration Version | `config_version` + 解析后数值的哈希 |
| Input Snapshot | `data_version`（输入指纹）、每个指标的 `inputs` |
| Calculation Status | 每个部分各自的 `status`（OK / PARTIAL / INSUFFICIENT_DATA / INFEASIBLE / INVALID_INPUT） |
| Data Quality Status | `quality{status, flags}` |

## 2. 质量标记（不会静默填补）

| 情况 | 标记 | 处理 |
|---|---|---|
| Missing Data | MISSING_DATA | 列出缺失项，相关数值为 None |
| Stale Data | STALE_DATA | 信号显示但不算确认；价格过期标记 |
| Incomplete History | INCOMPLETE_HISTORY | 缺失超过阈值的代码排除并列出，不用更短的样本冒充 |
| Invalid Price | INVALID_PRICE | 非正或非有限价格丢弃 |
| Corporate Action | CORPORATE_ACTION_ADJUSTED | 使用拆股 + 分红复权收盘价并注明 |
| Insufficient Sample | INSUFFICIENT_SAMPLE | 返回 None + 原因 |
| Model Instability | MODEL_INSTABILITY | 协方差修复、因子符号翻转 |
| Unsupported Asset | UNSUPPORTED_ASSET | 列出，不计入 |
| Infeasible Optimization | INFEASIBLE_OPTIMIZATION | 报告违反的约束，不给结果 |
| 模型组合无价格 | MODEL_WEIGHTS_UNPRICED | 状态 PARTIAL，列出代码 |
| 数据加载中 | PORTFOLIO_RISK_COLLECTING / COORDINATION_COLLECTING | 页面自动刷新 |

## 3. 信号有效期

每个信号有 `valid_until`；超过配置的最大年龄（CTA / 多周期 4 天、期权 1 天、DCF 120 天）即为 STALE。

## 4. 本次实测发现并修复的数据问题

| 问题 | 修复 |
|---|---|
| SPY 既是持仓又是基准时在相关矩阵中出现两次 | `align()` 对代码去重，加测试 |
| 模型组合用编造的成本价，未实现盈亏显示 0 | 模型持仓不再有成本价，显示"—"，加测试 |
| 加载中的占位数据被当作完整结果 | 页面识别加载状态 |
| 组合 Beta 被显示成百分比 | 改为数值格式 |

## 5. 已知数据限制

见 `13-open-items-and-limitations.md`：价格来自 Yahoo（延迟、未经正式库）；期权行情只覆盖 OTM 合约；实际持仓由用户输入；分类文件需要用户维护。
