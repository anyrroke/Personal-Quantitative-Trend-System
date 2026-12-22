# OTM / Deep OTM 分类引擎与深度虚值扫描器（otm-scan-v1）

状态：**IMPLEMENTED / TESTED**，等待用户验收（ACCEPTED 由用户决定）。2026-12-22。
需求来源：用户的"PQP 新增功能：OTM / Deep OTM 深度虚值期权识别与监控引擎"。

## 1. 复用和新增

| 层 | 文件 | 说明 |
|---|---|---|
| 数据源（扩展） | `src/pqp/market_data/providers/cboe.py` | `OptionQuote` 增加 delta/gamma/theta/vega/rho/prev_close（原来解析时丢弃）；新方法 `get_full_chain()` 一次取全部到期日和标的现价、时间戳 |
| 统一模型（扩展） | `src/pqp/market_data/options/normalize.py` | 新增 `from_cboe()`，映射为已有的 `OptionContract`；Greeks 标 VENDOR；卖价 0 视为"无卖盘"（`NO_ASK`），不算倒挂 |
| 计算引擎（新增） | `src/pqp/options_edge/otm.py` | 纯确定性 Python：分类、风险、扫描规则、过滤、排序。不联网、不存储、不用 LLM |
| 实时取数（新增） | `src/pqp/market_data/otm_live.py` | Cboe 优先，失败时用 Yahoo（Greeks 由 IV 模型计算并标注） |
| 历史快照（新增） | `src/pqp/services/otm_history.py` | 默认只在内存；设置 `PQP_OTM_HISTORY_DIR` 后写本地 JSON。**不碰 PostgreSQL** |
| 服务（新增） | `src/pqp/services/otm.py` | 缓存 5 分钟、并发共享一次拉取、首次超过 8 秒返回 COLLECTING |
| 接口（扩展） | `src/pqp/api/routers/edge.py` | 两个只读 GET 路由（见第 6 节） |
| 页面（新增） | `web/src/components/DeepOtmScanner.tsx`、`web/src/api/otmScan.ts` | 期权情报页新增"深度虚值扫描器"标签页，中英双语 |

旧的 `options_edge/deep_otm.py`（edge-v1，仅看涨、个股一页通在用）保持不变。

## 2. 数据源实际情况（2026-12-22 实测 NVDA、MU）

| 字段 | Cboe 免费延迟（主） | Yahoo（备用） | 长桥 | IBKR | ORATS |
|---|---|---|---|---|---|
| 买价/卖价 | 有 | 有 | **无** | 需本人登录 Gateway | 需付费 Key |
| 最新成交价、全日成交量、未平仓 | 有 | 有 | 有 | 同上 | 同上 |
| IV | 有（数据商） | 有（Yahoo 自算） | 有 | 同上 | 同上 |
| Delta/Gamma/Theta/Vega | **有（数据商）** | 无，模型计算 | **无** | 同上 | 同上 |
| 期权昨收价 | 有 | 无 | — | — | — |
| 逐笔成交 / 主动买卖方向 | **无** | 无 | 无 | — | 仅付费 |
| 合约乘数 | 无（按 100，调整合约标注） | 无 | — | — | — |

没有购买任何数据套餐。长桥缺买卖价和 Greeks，IBKR 需要用户本人登录，ORATS 需要付费 Key，所以都没有接入。

实测发现两个数据问题，都已在结果中标注：

1. 美东上午时，Cboe 的期权成交量和成交时间仍停在上一交易日，而标的现价是当天的。会标 `OPTION_DATA_FROM_EARLIER_SESSION` 和 `SOURCE_TIMESTAMP_MISMATCH`。历史快照按期权数据所属交易日记录。
2. Cboe 的 Delta 看起来是按前一天收盘价算的（NVDA 约 3 成合约与当前现价对不上）。引擎仍使用数据商给的真实 Delta，同时给出按当前现价算的 Black-Scholes 参考值 `model_delta`。两者相差超过 0.10 时标 `VENDOR_DELTA_INCONSISTENT_WITH_SPOT`，分类可信度降为"中"。

## 3. 分类算法和阈值（全部在 `OtmConfig`，可配置）

- **价格位置**：|K/S − 1| ≤ 1% 为 ATM。看涨期权 K < S 为实值（ITM），看跌期权 K > S 为实值，其余为虚值（OTM）。
- **OTM%**：
  - 看涨：max(0, (K − S)/S) × 100
  - 看跌：max(0, (S − K)/S) × 100
- **Moneyness**：看涨 S/K，看跌 K/S。
- **Delta 分类**（按 |Delta|）：
  - 0.40–0.60：NEAR_ATM
  - 虚值一侧：0.20–0.40 为 OTM，0.10–0.20 为 DEEP_OTM，0.05–0.10 为 VERY_DEEP_OTM，< 0.05 为 EXTREME_OTM
  - 实值一侧：用 1 − |Delta| 套同样的档位，得到 ITM / DEEP_ITM / VERY_DEEP_ITM / EXTREME_ITM
- **最终分类**：哪一侧由价格位置决定，档位由 Delta 决定。**实值期权永远不会被分成虚值。** Delta 与价格位置矛盾时标 `DELTA_DISAGREES_WITH_PRICE_STATE`，可信度降为"低"。
- **缺 Delta**：
  - 如果有 IV，用 Black-Scholes 由 IV 计算 Delta，标 `DELTA_MODEL_COMPUTED`。
  - 如果没有 IV，分类为 UNCLASSIFIED，标 `DELTA_UNAVAILABLE`。
  - 不会用执行价距离伪造 Delta。
- **可信度**：HIGH 必须同时满足：Delta 来自数据商、与现价一致、与价格位置一致、有双边报价、DTE > 0、未平仓 > 0。
- **DTE**：到期日减今天，两者都用美东日期。档位为 0–7、8–30、31–60、61–90、90+。已到期合约排除并计数；0 DTE 会标注。

## 4. 权利金和买方风险

- **单价**：有效双边报价时用中间价，否则用最新成交价（标注）。
- **全日权利金** = 成交量 × 最新成交价 × 合约乘数。这是近似值，因为数据源不提供全天成交均价。
- **单笔权利金**：需要逐笔成交数据，现有数据源都没有，所以恒为空，并标 `TRADE_LEVEL_DATA_UNAVAILABLE`。
- **合约乘数**：默认 100；可以传入非标准乘数（标 `NON_STANDARD_MULTIPLIER`）。根代码含数字的调整合约（如 B1VDA、NVDA1）标 `ADJUSTED_CONTRACT_MULTIPLIER_UNVERIFIED`。
- **最大损失** = 单价 × 乘数。
- **盈亏平衡价**：看涨 K + 单价，看跌 K − 单价。另外给出距现价百分比、到期变实值需要的涨跌幅、买卖价差占中间价百分比。
- **流动性风险**：考虑未平仓 < 100、成交量 < 10、无双边报价、价差 > 10%。无双边报价或命中两项以上为"高"，命中一项为"中"，都不命中为"低"。
- 每条结果都带 `DELTA_IS_NOT_PROBABILITY`。

## 5. 异动扫描规则（UNCALIBRATED 研究规则）

| 信号 | 条件 |
|---|---|
| LOW_DELTA_LARGE_CALL / PUT | 虚值，\|Delta\| < 0.10，全日权利金 ≥ 10 万美元 |
| OTM_VOLUME_SURGE | 虚值，成交量 ≥ 500，且 成交量/未平仓 ≥ 2（或未平仓为 0） |
| VOLUME_ABOVE_HISTORY | 成交量 ≥ 之前交易日均值 × 3（至少 3 个历史交易日） |
| OI_CHANGE | \|未平仓变化\| ≥ 500，且 ≥ 前一交易日的 50% |
| IV_JUMP | IV 比前一交易日高 ≥ 10 个百分点，或高 ≥ 25% |
| STRIKE_CLUSTER | 同一类型 ≥ 3 个执行价出现 OTM_VOLUME_SURGE |
| CONSECUTIVE_STRIKES | 同一到期日 ≥ 3 个相邻虚值执行价，成交量都 ≥ 200 且 ≥ 未平仓 |
| PRICE_AND_VOLUME_SPIKE | 深度虚值，价格 ≥ 昨收 × 1.5，且 成交量/未平仓 ≥ 1 |

- **历史规则**：只用严格早于当前交易日的快照，避免看到未来数据。没有历史时这三条规则标为"未评估"，不当作"无异动"。
- **成交性质**：大额（全日权利金 ≥ 10 万美元）、异常（有信号）、普通。
- **疑似多腿组合**：同一到期日两个合约成交量相差 ≤ 2%（各 ≥ 500 张），且执行价相距 ≤ 现价的 10%。
- **方向**：没有主动买卖数据时一律为 UNKNOWN；疑似多腿时也一定是 UNKNOWN。看涨成交多不等于机构看涨，看跌成交多也不等于机构看跌。

## 6. 接口

- `GET /api/v1/options/otm-scan/{symbol}`
  - 参数：`option_type`、`classes`（逗号分隔）、`delta_min/max`（按 \|Delta\|）、`dte_min/max`、`iv_min/max`（小数）、`min_premium`、`min_vol_oi`、`signals_only`、`sort`（premium/delta/volume/otm/iv/dte/vol_oi）、`ascending`、`limit`（≤ 500）、`refresh`。
  - 需要登录，只读。
- `GET /api/v1/options/otm-scan/{symbol}/contract/{contract}`：单个合约详情，包括 IV 历史（如有记录）。
- 所有结果都带 `UNVERIFIED_SIGNAL`、`NO_ADVICE`、`UNCALIBRATED_RULES`、`FLOW_DIRECTION_UNKNOWN`。
- 两个数据源都失败时返回 INSUFFICIENT_DATA 和 `DATA_SOURCE_UNAVAILABLE`，以及错误原因，没有任何行数据。

## 7. 测试

- **后端**：`tests/unit/otm/` 共 41 个测试，覆盖需求的 15 种情况，外加 Cboe 转换、缓存、并发、时间点历史、API 鉴权和参数校验。测试中禁止联网，不使用任何交易账户。
- **前端**：`web/tests/otmScanner.test.tsx` 共 6 个测试：标签页、筛选参数、表格、详情、无数据源、首次拉取轮询、英文模式。
- **复现命令**：
  - `uv run --offline pytest tests/unit/otm`
  - `cd web && npx vitest run tests/otmScanner.test.tsx`

## 8. 尚未解决

- 没有逐笔成交，所以单笔权利金和主动买卖方向都拿不到，这需要付费数据（如 ORATS 的 time & sales）。
- 历史类规则需要连续几个交易日的快照。默认快照只在内存里，重启就会丢；设置 `PQP_OTM_HISTORY_DIR` 才会保存到本地文件。
- Cboe 的 Delta 与当前现价不一致的问题来自数据源本身，引擎只能标注，无法修正。
- 规则阈值未经历史校准。
