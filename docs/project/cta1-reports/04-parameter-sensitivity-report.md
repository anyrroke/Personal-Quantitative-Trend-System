# CTA-1 参数敏感性报告（Parameter Sensitivity Report）

- 状态: IMPLEMENTED / TESTED / PENDING REVIEW（最终验收由用户决定）
- 生成时间: 2026-12-22 11:19 UTC（脚本 `scripts/cta1_reports.py`，可重跑复现）
- 参数: `cta-v1`，参数哈希 `2a14529ee80b`；回测引擎 `cta-bt-v1`；观察池 `cta-universe-v1`
- 数据: Yahoo 日线（延迟，拆股 + 分红复权），按需读取，**不是**正式库里经准入的 K 线（CLAUDE.md 5.1 的 `load_bars`）；只读，不写数据库
- 这是用真实历史行情做的模拟（成本、滑点、冲击是模型假设），不是测试用的合成数据

规则：UNSTABLE when Sharpe changes sign across the grid or spreads > 0.5。结论：**STABLE**。

| 参数 | 夏普 | 年化 | 最大回撤 | 卡玛 | 交易次数 |
|---|---|---|---|---|---|
| direction_threshold=0.15, stop_atr=2.5, breakout_slow=40 | 0.19 | 1.1% | -19.2% | 0.06 | 2,454 |
| direction_threshold=0.15, stop_atr=2.5, breakout_slow=55 | 0.21 | 1.2% | -17.9% | 0.07 | 2,332 |
| direction_threshold=0.15, stop_atr=3.5, breakout_slow=40 | 0.48 | 3.5% | -14.5% | 0.24 | 2,454 |
| direction_threshold=0.15, stop_atr=3.5, breakout_slow=55 | 0.51 | 3.6% | -13.4% | 0.27 | 2,332 |
| direction_threshold=0.25, stop_atr=2.5, breakout_slow=40 | 0.20 | 1.2% | -20.9% | 0.06 | 2,510 |
| direction_threshold=0.25, stop_atr=2.5, breakout_slow=55 | 0.23 | 1.5% | -20.1% | 0.07 | 2,430 |
| direction_threshold=0.25, stop_atr=3.5, breakout_slow=40 | 0.51 | 3.7% | -16.1% | 0.23 | 2,510 |
| direction_threshold=0.25, stop_atr=3.5, breakout_slow=55 | 0.54 | 3.9% | -14.8% | 0.27 | 2,430 |

汇总：

```json
{
 "version": "cta-wf-v1",
 "mode": "ensemble",
 "sharpe": {
  "min": 0.187776040973519,
  "max": 0.5362304703870897,
  "median": 0.35898618033353896,
  "spread": 0.34845442941357074
 },
 "calmar_median": 0.15271085134857804,
 "max_drawdown_worst": -0.2085069937767141,
 "share_better_drawdown_than_buy_hold": 1.0
}
```
