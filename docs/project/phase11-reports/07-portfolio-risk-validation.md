# Portfolio Risk 计算验证报告

- 状态: TESTED / PENDING INDEPENDENT REVIEW
- 方法：可手算的固定小例子 + 已知答案的闭式解 + 固定种子的合成数据；全部在内存里，不连数据库

## 1. 手算核对（`tests/unit/portfolio_risk/test_math_validation.py`，15 项）

| 项目 | 测试 | 核对内容 |
|---|---|---|
| 组合波动、VaR、风险贡献 | `test_portfolio_volatility_var_and_contributions_match_hand_calculation` | 交替收益序列的样本矩可手算；Euler 分解：成分 VaR 之和 = VaR，风险贡献之和 = 1 |
| 历史 VaR / ES | `test_historical_var_and_es_use_the_kth_worst_return` | 第 k 个最差收益 k = ⌈n(1 − α)⌉ |
| 蒙特卡洛 VaR | `test_monte_carlo_var_agrees_with_parametric_for_a_linear_book`、`..._reproducible_with_its_seed` | 线性组合与参数法一致；10 日 = √10 × 1 日；同种子结果相同 |
| 回撤 | `test_drawdown_on_a_known_path` | 净值 1.1, .88, .924, .8316, 1.08108 的回撤逐点手算 |
| 集中度 | `test_concentration_hhi_and_effective_n` | HHI、有效数量 |
| 协方差 | `test_ledoit_wolf_shrinks...`、`test_non_psd_matrix_is_repaired_and_flagged`、`test_short_sample_is_insufficient...` | 收缩方向、半正定、修复后标记、样本不足返回 None |
| 估值 | `test_valuation_with_fx_shorts_and_missing_price`、`test_shorts_rejected_unless_allowed`、`test_option_needs_its_real_multiplier` | 汇率、做空、缺价格不按 0、期权乘数 |
| 交易重放 | `test_average_cost_replay_realised_pnl_and_fees`、`test_nav_curve_excludes_external_flows...` | 已实现盈亏 = 5 × (130 − 110) − 1 − 2 = 97；外部资金不算收益 |

## 2. 引擎测试（`test_engines.py`，27 项）

| 模块 | 代表测试 |
|---|---|
| 数据对齐 | 不使用未来价格；历史太短的代码排除并列出；只用共同交易日；无效价格、过期数据标记；同一代码只出现一次 |
| 压力测试 | 因子冲击通过相关性传导（不是简单相加）；半导体暴跌 + 主题叠加 + 回撤；相关性崩溃使 VaR 上升；历史重演；未知因子报告而不编造；买入认沽期权在暴跌中全量重定价后盈利 |
| 因子 | 回归能还原已知暴露；共线性被标记 |
| 预算 | ERC 与风险预算；超限列出主要来源和可行调整建议；算不出的指标是 UNKNOWN 而不是"合规" |
| 优化 | 两资产最小方差 = 闭式解；上下限、行业组、现金、换手都被遵守；不可行约束被报告；两个不相关资产的最大夏普 = 切点组合；目标波动、风险平价；均衡收益不带观点；敏感性分析结果确定 |
| 期权 | 敞口用乘数和符号、不用权利金；供应商 Greeks 完整时直接使用 |
| 引擎 / What-if | 完整报告包含所有部分和治理字段；What-if 不改变原组合且 NAV 不变；股票 + 期权混合组合；全部无价格时为 INSUFFICIENT_DATA |
| 市场状态 / 分类 | Regime 只缩放限额、增加检查项；分类文件必须有版本、拒绝重复 |

## 3. 优化器边界和数值稳定性

- 不可行：上下限之和与预算矛盾、行业上限低于下限之和 → 求解前就报告 INFEASIBLE_OPTIMIZATION；求解后约束残差 > 1e-6 也报告，不会把"尽力而为"的结果当成可行。
- 步长：FISTA 用 Gershgorin 上界的安全步长，不会发散。
- 协方差非正定时先修复并标记。
- 目标波动高于风险组合本身的波动时不加杠杆，明确说明达不到。

## 4. 结果

`uv run --offline pytest -q tests/unit/portfolio_risk` → **75 passed**（含服务、接口、架构测试）。
