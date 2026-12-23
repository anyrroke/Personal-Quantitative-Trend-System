# CTA / Multi-Timeframe / Options / DCF 联动说明

- 状态: IMPLEMENTED / TESTED / PENDING INDEPENDENT REVIEW

## 1. 四类信号从哪里来（全部是已有引擎的真实输出，不重算）

| 策略 | 来源 | 标准化后 | 周期 | 过期时间（配置） |
|---|---|---|---|---|
| CTA | `CtaService.rows` 的日线合成分（composite） | 方向 + 强度 + 置信度 | MEDIUM（中长期趋势） | 4 天 |
| 多周期 MTF_1D/4H/1H/30M/15M | CTA 多周期引擎每个周期的趋势分 | 方向 + 分数 | 1D MEDIUM；4H/1H SHORT；30M/15M INTRADAY | 4 天 |
| 期权动量 | 期权情绪 `directional_optimism`（数据中心运行时）；否则期权一页通的 25-delta 风险逆转 | 方向 | SHORT | 1 天 |
| DCF | `valuation.symbol_valuation` 的安全边际 / 估值区间 | 低估 / 合理 / 高估（**估值背景，不是交易信号**） | LONG | 120 天 |

源引擎输出放在每个信号的 `raw` 字段里原样保留。过期的信号仍然显示，但**不算作确认**。

## 2. 如何组合

1. **一致性**（不投票、不平均）：长期方向只看 CTA + 1D，全部同号才有方向；短期行相对长期判断"确认 / 转弱 / 破位"。15 分钟不能推翻长期结论。
2. **冲突**分开列出，每一条都有类型、涉及策略、原因、严重程度和处理方式：
   - A 机会冲突：长期方向分歧，或期权强烈反向
   - B 时机冲突：长期有方向，短期转弱或破位 → 加仓分阶段（配置比例 0.5）
   - 确认度冲突：期权中性或轻度反向 → 确认度下降，**不是预测反转**
   - C 估值冲突：趋势和 DCF 反向 → 趋势信号不被否定，只提示
   - D 组合风险冲突：有机会，但组合预算放不下
   - E 数据冲突：信号过期、未知、失败，或不同来源价格不一致（容差 2%）
3. **组合风险检查**：把建议交易代入组合风险引擎，资产、行业、主题、组合层面所有预算一起检查。
4. **市场状态**（来自 SPY 的 CTA 状态，也可在页面上模拟）只缩放限额，例如高波动时单资产风险贡献上限 0.25 → 0.20。
5. **建议仓位** = 模型目标（CTA 自己的仓位）× 风险允许比例 × 冲突分阶段比例。只做多的组合里，CTA 的做空目标按 0% 处理。

## 3. 任一策略不可用时

| 情况 | 结果 | 测试 |
|---|---|---|
| 期权数据没有 | OPTIONS = UNKNOWN，其他策略照常 | `test_options_unknown_when_missing...`、`test_a_blocking_options_source...` |
| 估值没有 | DCF = UNKNOWN（INSUFFICIENT_DATA） | 浏览器实测（NVDA） |
| CTA 过期 | 长期方向 UNKNOWN，仓位 0，冲突 E | `test_scenario_h_stale_signal...` |
| 信号还在加载 | 返回 COORDINATION_COLLECTING，页面自动刷新 | `test_collecting_then_report...`、`test_past_the_request_budget...` |
| 协同整体不可用 | 组合风险引擎不受影响（它不依赖协同） | `test_risk_engine_does_not_depend_on_strategies_or_coordination` |

## 4. 实际例子（2026-12-23 浏览器实测，真实延迟数据）

NVDA（示例模型组合当前 10%）：CTA 强烈看跌（−0.68），1D/4H/30M/15M 看跌，1H 中性；期权、估值未知；整体"分歧"，时机冲突 B；CTA 给出的目标是 −1.27%（做空），组合只做多 → 建议 0%，模拟动作"减仓"。这只是研究输出，平台不会下单。
