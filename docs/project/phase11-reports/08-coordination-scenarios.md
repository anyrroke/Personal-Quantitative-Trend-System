# Strategy Coordination 情景测试报告

- 状态: TESTED / PENDING INDEPENDENT REVIEW
- 文件：`tests/unit/portfolio_risk/test_coordination.py`（19 项），合成固定数据

## 1. 需求情景 A–I

| 情景 | 测试 | 预期和实际结果 |
|---|---|---|
| A 全部确认、预算充足 | `test_scenario_a_all_confirmed_budget_available` | 整体 ALIGNED；加仓到 10%；交易后没有超限 |
| B 行业预算已超限 | `test_scenario_b_sector_budget_breached_blocks_semiconductor_adds` | 半导体风险贡献 > 45% 时，所有半导体加仓建议 = 0，冲突 D；"恢复"方案使行业 ≤ 45%；不受约束的方案被标为不推荐 |
| C 时机冲突 | `test_scenario_c_timing_conflict_stages_the_increase` | 长期看多、短期破位 → 冲突 B，加仓按 0.5 分阶段（允许 10% → 建议 5%） |
| D 期权转弱 | `test_scenario_d_options_weakening_is_confirmation_not_reversal` | 确认度冲突，说明"不是预测反转"；不判为 A 类；仍可加仓 |
| E 估值冲突 | `test_scenario_e_valuation_conflict_does_not_negate_trend` | 严重程度 HIGH，趋势信号不被否定，仍可加仓 |
| F Beta / VaR 超限 | `test_scenario_f_beta_and_var_limits_take_precedence` | 组合层面超限时，所有加仓建议 = 0，冲突 D |
| G 牛市 → 高波动 | `test_scenario_g_bull_to_high_volatility_recomputes_budget_and_targets` | 状态从 BULL_TREND 变 HIGH_VOLATILITY；波动上限下调；同一代码的建议权重变小 |
| H 信号过期 | `test_scenario_h_stale_signal_is_not_a_current_confirmation` | CTA = STALE；长期方向 UNKNOWN；仓位 0；冲突 E |
| I 单资产风险降、行业集中升 | `test_scenario_i_asset_risk_falls_but_sector_concentration_rises` | 用同行业的另一只股票替换 NVDA，单资产风险贡献下降，但行业风险贡献上升 → 不建议新增风险（NO_NEW_RISK），绑定约束是行业 |

## 2. 其他协同测试

| 测试 | 内容 |
|---|---|
| `test_direction_thresholds_and_unknown` | 方向阈值；没有值就是 UNKNOWN |
| `test_cta_adapter_keeps_raw_and_reads_long_only_negative_trend_as_bearish` | 原始输出保留；负趋势读作看跌 |
| `test_options_unknown_when_missing_and_risk_reversal_fallback` | 没期权数据 = UNKNOWN；有风险逆转时用备用来源 |
| `test_dcf_is_valuation_context_not_a_trading_signal` | DCF 只是估值背景 |
| `test_requirement_example_mu_mixed` | 需求里 MU 的例子：长期 / 短期 / 期权 / 估值分开显示 |
| `test_15m_never_overturns_the_long_term_view` | 15 分钟不推翻长期 |
| `test_sector_budget_is_shared_between_bullish_names` | 同行业多个看多代码共享行业预算，不会各自用满 |
| `test_regime_classification` | 六种市场状态分类 |
| `test_strategy_what_if_group_scale_replace_and_alignment` | 策略 What-if：按组缩放、替换、前后一致度 |
| `test_long_only_book_never_gets_a_short_suggestion` | 只做多组合里 CTA 做空目标按 0%，并附说明（浏览器实测发现后补的测试） |

## 3. 浏览器实测（真实延迟数据，2026-12-23）

示例模型组合 22 个代码：状态 PARTIAL（期权、估值数据部分缺失，如实标记）；市场状态 HIGH_VOLATILITY，限额按配置下调；NVDA 详情显示 8 条信号、时机冲突、建议 0%。点击 What-if（NVDA −10%）：年化波动 24.27% → 20.50%，Beta 1.39 → 1.14，CTA 一致度 16.25% → 18.57%，原组合未改动。
