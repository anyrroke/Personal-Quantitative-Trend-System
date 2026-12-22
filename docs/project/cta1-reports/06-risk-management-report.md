# CTA-1 风险管理报告（Risk Management Report）

- 状态: IMPLEMENTED / TESTED / PENDING REVIEW（最终验收由用户决定）
- 生成时间: 2026-12-22 11:19 UTC（脚本 `scripts/cta1_reports.py`，可重跑复现）
- 参数: `cta-v1`，参数哈希 `2a14529ee80b`；回测引擎 `cta-bt-v1`；观察池 `cta-universe-v1`
- 数据: Yahoo 日线（延迟，拆股 + 分红复权），按需读取，**不是**正式库里经准入的 K 线（CLAUDE.md 5.1 的 `load_bars`）；只读，不写数据库
- 这是用真实历史行情做的模拟（成本、滑点、冲击是模型假设），不是测试用的合成数据

## 1. 规则

| 项目 | 设置 |
|---|---|
| 单笔止损风险 | 0.50% 资金，止损 = 3.0 × ATR(20) |
| 单笔波动目标 | 10% 年化（波动下限 15%，低波动不会无限放大仓位） |
| 单票上限 | 20% |
| 流动性上限 | 1% × 20 日平均成交额 |
| 组合总敞口 / 净敞口 | 150% / 100% |
| 板块上限 | 40% |
| 组合热度上限 | 6%（各仓位止损风险之和） |
| 组合波动目标 | 12%（只缩小，不放大） |
| 回撤警戒 | 15% |
| 市场状态缩放 | TRENDING 1.0, TRANSITION 0.75, RANGING 0.5, HIGH_VOLATILITY 0.5 |

## 2. 当前模拟组合（按最新收盘，100 万模拟资金）

| 股票 | 日期 | 趋势分 | 方向 | 状态 | 置信度 | 权重 | 约束 |
|---|---|---|---|---|---|---|---|
| PANW | 2026-12-21 | 96.63 | LONG | TRENDING | 1.00 | 3.4% | RISK_BUDGET |
| NET | 2026-12-21 | 92.89 | LONG | TRANSITION | 1.00 | 2.0% | RISK_BUDGET |
| CRWD | 2026-12-21 | 84.79 | LONG | RANGING | 0.75 | 1.4% | RISK_BUDGET |
| AMZN | 2026-12-21 | 78.28 | LONG | RANGING | 0.75 | 2.7% | RISK_BUDGET |
| META | 2026-12-21 | 72.64 | LONG | TRANSITION | 0.76 | 3.3% | RISK_BUDGET |
| FFIV | 2026-12-21 | 72.03 | LONG | TRANSITION | 0.78 | 2.4% | RISK_BUDGET |
| AAPL | 2026-12-21 | 67.52 | LONG | RANGING | 0.59 | 2.9% | RISK_BUDGET |
| TSLA | 2026-12-21 | 64.93 | LONG | HIGH_VOLATILITY | 0.50 | 1.2% | RISK_BUDGET |
| MU | 2026-12-21 | 53.45 | NEUTRAL | RANGING | 0.36 | 0.0% | BELOW_DIRECTION_THRESHOLD |
| AMD | 2026-12-21 | 52.90 | NEUTRAL | RANGING | 0.59 | 0.0% | BELOW_DIRECTION_THRESHOLD |
| WDC | 2026-12-21 | 52.32 | NEUTRAL | RANGING | 0.36 | 0.0% | BELOW_DIRECTION_THRESHOLD |
| SNOW | 2026-12-21 | 48.78 | NEUTRAL | RANGING | 0.16 | 0.0% | BELOW_DIRECTION_THRESHOLD |
| MRVL | 2026-12-21 | 46.59 | NEUTRAL | RANGING | 0.22 | 0.0% | BELOW_DIRECTION_THRESHOLD |
| QQQ | 2026-12-21 | 45.12 | NEUTRAL | HIGH_VOLATILITY | 0.39 | 0.0% | BELOW_DIRECTION_THRESHOLD |
| SPY | 2026-12-21 | 37.59 | SHORT | HIGH_VOLATILITY | 0.39 | -2.8% | RISK_BUDGET |
| DIA | 2026-12-21 | 31.24 | SHORT | HIGH_VOLATILITY | 0.62 | -4.3% | RISK_BUDGET |
| MSFT | 2026-12-21 | 30.96 | SHORT | TRENDING | 1.00 | -4.0% | RISK_BUDGET |
| IWM | 2026-12-21 | 30.08 | SHORT | TRENDING | 0.83 | -7.6% | RISK_BUDGET |
| SMH | 2026-12-21 | 29.60 | SHORT | HIGH_VOLATILITY | 0.62 | -1.4% | RISK_BUDGET |
| GOOGL | 2026-12-21 | 22.96 | SHORT | RANGING | 0.62 | -2.3% | RISK_BUDGET |
| NVDA | 2026-12-21 | 18.48 | SHORT | HIGH_VOLATILITY | 0.62 | -1.3% | RISK_BUDGET |

## 3. 组合风险

| 指标 | 数值 |
|---|---|
| 总敞口 | 43.1% |
| 净敞口 | -4.4% |
| 最大单票 | 7.6% |
| HHI | 0.09 |
| 组合热度 | 4.3% |
| 组合年化波动 | 4.4% |
| 波动目标缩放 | 1.00 |
| 近一年模拟回撤（当前/最大） | -7.8% / -7.9% |
| 越限 | 无 |

板块敞口：

| 板块 | 总 | 净 |
|---|---|---|
| Semiconductors | 1.3% | -1.3% |
| Hardware | 2.9% | 2.9% |
| Software | 13.3% | 5.2% |
| Consumer | 3.9% | 3.9% |
| Communication | 5.6% | 1.0% |
| Index | 16.1% | -16.1% |

风险贡献：

| 股票 | 风险贡献 |
|---|---|
| PANW | 27.7% |
| NET | 18.5% |
| CRWD | 12.8% |
| FFIV | 12.2% |
| IWM | 8.2% |
| META | 7.6% |
| DIA | 3.7% |
| NVDA | 3.2% |
| SMH | 2.7% |
| GOOGL | 1.6% |
| SPY | 1.5% |
| TSLA | 1.4% |
| MU | -0.0% |
| AMD | -0.0% |
| MRVL | -0.0% |
| WDC | -0.0% |
| SNOW | 0.0% |
| QQQ | -0.0% |
| AMZN | -0.3% |
| AAPL | -0.3% |
| MSFT | -0.5% |

全部是模拟仓位，不对应任何真实账户，平台不会下单。
