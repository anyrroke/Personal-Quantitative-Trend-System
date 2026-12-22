# CTA-1 架构报告（Architecture Report）

- 状态: IMPLEMENTED / TESTED / PENDING REVIEW（最终验收由用户决定）
- 版本: 引擎 `cta-v1`（参数哈希 `2a14529ee80b`），回测 `cta-bt-v1`，走步 `cta-wf-v1`，观察池 `cta-universe-v1`
- 日期: 2026-12-22

## 1. 总体结构

```
Yahoo（延迟，拆股+分红复权）
   │  pqp.market_data.cta_live      只读取数：日线 20 年、1h 约 730 天、15m 约 60 天（含盘前盘后）
   ▼
pqp.services.cta.CtaService         缓存 15 分钟、同一股票只取一次、首次慢时先回 CTA_COLLECTING
   │  build_bundle（线程里算）       清洗 → 复权 → 时段标记 → 4h/30m 合成 → 全部日线指标
   ▼
pqp.strategies.cta（纯计算）
   config · data_adapter · momentum · moving_average · breakout · volatility_target
   regime_detector · multi_timeframe · ensemble · position_sizing · execution_signals
   portfolio_risk · backtest · walk_forward · reporting
   ▼
pqp.api.routers.cta                 GET /api/v1/cta/{config,overview,signal/{symbol},portfolio,backtest}
   ▼
web/src/pages/CtaPage.tsx           12 个板块 + 股票/板块/指数/周期/方向筛选，中英文
```

## 2. 依赖边界（有自动测试保证）

| 层 | 只允许依赖 | 测试 |
|---|---|---|
| `pqp.strategies.cta` | 标准库、`pqp.factors.indicators`、`pqp.backtest.costs/metrics` | `tests/unit/phase9/test_layering.py`（引擎包只能被 services 组合） |
| `pqp.services.cta` | strategies、`pqp.calendar`；取数模块在函数里懒加载 | 同上 + `test_architecture.py`（业务代码不直接加载供应商） |
| `pqp.api.routers.cta` | 只调一个服务方法并封装成统一信封 | `test_layering.py`、OpenAPI 快照 |
| 页面 | 只发筛选条件、只显示服务器算好的数 | `web/tests/ctaPage.test.tsx` |

- 不读写数据库、不迁移、不写正式历史数据；不连券商、不下单；`execution_signals` 只给"参考动作"，每条都带"平台不会下单"。
- 观察池、板块、指数 ETF、代码别名（F5→FFIV）在 `config/cta_universe.yaml`（CLAUDE.md 规则 3：不硬编码监控列表）；页面上可随时输入其他股票。
- 所有参数集中在 `CtaConfig`（冻结 dataclass），每个结果都带版本号和参数哈希；观察池不进参数哈希。

## 3. 服务约定

- 返回 `ServiceResult`：研究信号一律 `UNVERIFIED`，状态最多 `PARTIAL`（平台统一规则），标记含 `UNVERIFIED_SIGNAL`、`NO_ADVICE`、`UNCALIBRATED_RULES`、`SIMULATED_POSITIONS_ONLY`。
- 取数失败: 该股票进 `failed` 列表并带 `DATA_SOURCE_UNAVAILABLE`/`SOME_SYMBOLS_UNAVAILABLE`，**绝不**用假数据补。
- 首次取数等待 4 秒（API 请求总超时 10 秒），没取完先回 `CTA_COLLECTING`，页面每 3 秒自动重试。
- 回测在线程里算，按（股票、区间、参数哈希）缓存 6 小时；没算完回 `CTA_BACKTEST_RUNNING`，页面轮询。

## 4. 无未来数据的保证

1. 第 t 天收盘出信号，第 t+1 天开盘成交（`backtest.run`）。
2. 唐奇安通道只用 t 之前已完成的 K 线（`breakout.channel`）。
3. 组合权重里的相关性每 21 天用"截至当天"的数据重估（`ensemble.composite_series`）。
4. 走步检验训练期和测试期不重叠（训练期结束日 = 测试期开始前一天）。
5. 测试 `test_no_lookahead_future_bars_never_change_past_signals_or_equity`：把第 700 天之后的价格改成任意值，之前的全部信号、状态、净值必须一模一样。

## 5. 已知限制（详见 `../cta1-design.md` 第 6 节）

- 数据是按需读取的 Yahoo 日线，不是正式库里经准入的 K 线（`load_bars`），所以回测是"真实数据模拟"，不是正式回测。
- 复权因子来自供应商，最新一根的因子 = 1；过去价格整体缩放不影响以比例计算的指标。
- 日内历史短（1h 约 2 年、15m 约 60 天），多周期只影响当前信号，回测只用日线。
