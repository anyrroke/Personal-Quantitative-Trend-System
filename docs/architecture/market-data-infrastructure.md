# Phase 3 Market Data Infrastructure — 架构设计（Phase 3A）

状态：Phase 3A 设计已审核；**Phase 3B（yfinance 历史行情）已实施，待验收**（2026-11-07）。3B 实施记录见文末 §11。

代码落点：

| 内容 | 位置 |
|---|---|
| Provider 接口、请求/结果模型、能力声明 | `src/pqp/market_data/providers/base.py` |
| 错误分类（可重试/不可重试） | `src/pqp/market_data/providers/errors.py` |
| Provider 注册表（按能力发现、可用性判定） | `src/pqp/market_data/providers/registry.py` |
| 运行配置（限流、重试、超时、开关） | `config/providers.yaml` + `providers/config.py` |
| 数据源优先级解析 | `src/pqp/market_data/priority/resolver.py` |
| 事件总线契约 | `src/pqp/market_data/realtime/events.py` |
| 数据质量契约、阈值、评分 | `src/pqp/market_data/quality/base.py` |
| 基本面 / 申报 / 宏观领域模型 | `src/pqp/core/models/fundamentals.py` |
| 适配器契约测试（3B 起每个适配器必须通过） | `tests/contracts/provider_contract.py` |

---

## 1. 总体架构

### 1.1 分层与依赖方向

```
                        ┌──────────────────────────────────────────────────────────────┐
  入口层（平级）          │  cli (mdata)        services/collector (常驻)    api (后续)   │
                        └───────────┬──────────────────────┬──────────────────┬────────┘
                                    │ 只调用业务服务，不含业务逻辑            │
                        ┌───────────▼──────────────────────▼──────────────────▼────────┐
  采集与编排              │  history (补数/增量)   realtime (订阅/看门狗/重连)   scheduler    │
                        │  ── 统一经过：RateLimiter · RetryPolicy · CircuitBreaker ──     │
                        └───────┬───────────────┬───────────────┬────────────┬──────────┘
                                │               │               │            │
                     ┌──────────▼───┐  ┌────────▼──────┐ ┌──────▼─────┐ ┌────▼──────────┐
  决策                │ priority     │  │ quality       │ │ EventBus   │ │ instruments   │
                     │ 规则→回退链   │  │ 检查→状态/评分 │ │ (进程内)    │ │ registry       │
                     └──────────────┘  └───────────────┘ └────────────┘ └───────────────┘
                                │  只依赖 providers.base / registry（契约）
                     ┌──────────▼─────────────────────────────────────────────────────┐
  Provider 契约       │ Provider · QuoteSnapshot · QuoteStream · HistoricalBars · Corp.  │
                     │ Actions · Fundamentals · FinancialStatements · Filings · Macro   │
                     └──────────┬─────────────────────────────────────────────────────┘
                                │ 每个供应商一个独立适配器模块，互不依赖，SDK 懒加载
     ┌──────────┬──────────┬────▼─────┬──────────┬──────────┬──────────┬──────────┐
     │longbridge│  ibkr    │ yfinance │   fmp    │alpha_vant│sec_edgar │  fred    │
     └──────────┴──────────┴──────────┴──────────┴──────────┴──────────┴──────────┘
                                │
  存储（PostgreSQL）  raw.payloads ──raw_ref_id──▶ md / fund / macro ──选优──▶ curated
                     ref.*（注册表、优先级）  dq.*（质量、健康）  ops.*（运行，计划 0004）
```

规则（已由 `tests/unit/test_architecture.py` 自动校验）：
- `pqp.core` 不依赖数据库、YAML、供应商 SDK。
- 供应商 SDK 只能在 `providers/` 内被 import；适配器之间互不 import。
- `providers/` 以外的代码只能 import 契约模块（`base`、`registry`、`errors`、`config`），不能 import 某个供应商适配器。
- 只有 `pqp.calendar` 可以使用交易日历库。

### 1.2 一次历史数据请求的数据流（3B 实现）

```
Scheduler/CLI ─▶ HistoryService.backfill(instrument, interval, window)
   1. registry.resolve_mapping(instrument, source)        → SymbolRef（含验证状态）
   2. priority.resolve_sources(BAR, asset_type, interval) → [源1, 源2, ...] 回退链
      ∩ provider_registry.candidates(HISTORICAL_BARS, asset_type, interval)
      − 不健康 / 配额耗尽 / 映射 FAILED 的源
   3. 对源1：RateLimiter.acquire() → provider.fetch_bars() → RetryPolicy 处理可重试错误
   4. 先写 raw.payloads（append-only）得到 raw_id → 记录补 raw_ref_id
   5. quality 检查 → quality_status / quality_score；问题写 dq.events
   6. upsert md.bars（每源一行；值变化自动归档 bar_revisions）
   7. 更新 ops.ingestion_watermarks；写 ops.ingestion_runs 结果
   8. 失败且不可重试 → 记录并尝试回退链下一个源（不覆盖已有源的数据）
```

### 1.3 实时数据流（3C 实现）

```
collector 进程
 ├─ StreamSupervisor(longbridge)
 │    connect → subscribe(监控列表) → messages() ──▶ normalize ──▶ EventBus.publish(QUOTE)
 │    心跳看门狗：N 秒无消息 / DISCONNECTED → 指数退避重连 → 重新订阅
 │    监控列表变化（轮询 ref.watchlist_members）→ subscribe/unsubscribe 差量
 ├─ 订阅者：QuotePersister（批量写 md.quotes + raw，按秒聚合）
 ├─ 订阅者：RealtimeQuality（延迟、时间戳、跳价、盘口交叉 → dq.events / QUALITY 主题）
 └─ 订阅者：（后续）WebSocket 网关 —— 届时把 EventBus 换成 Redis，生产者/消费者不变
```

### 1.4 进程模型（云端长期运行）

| 进程 | 职责 | 生命周期 |
|---|---|---|
| `collector`（3C） | 实时订阅、调度器、持久化、实时质量 | 常驻，systemd/容器托管，崩溃自动拉起 |
| `mdata` CLI | 运维操作、手动补数、健康检查 | 一次性 |
| `api`（后续阶段） | REST + WebSocket，只读数据层 | 常驻，与 collector 独立 |

- 采集与浏览器完全无关：浏览器只连 API；关闭浏览器不影响 collector。
- 优雅停止：SIGTERM → 停止接收新任务 → 取消订阅 → 等待在途请求（超时上限）→ 刷新缓冲写库 → 写 `ops.ingestion_runs` 结束状态 → 关闭连接 → 退出码 0。
- 重启恢复：从 `ops.ingestion_watermarks` 续传；持久化配额计数避免重启后超额。
- 当前不引入 Redis：单 collector 进程内的 asyncio 事件总线足够；Redis 仅在 API 进程需要接收实时推送时（Web 阶段）引入。

---

## 2. 数据源能力对比（声明能力，**均未实测**）

图例：● 支持　◐ 有限/需付费或特定权限　○ 不支持　? 未知。所有条目来自供应商公开文档与一般认知，**3B–3D 由 `verify()` 实测后才可信**；实测结果写入 `dq.provider_status`，本表随之更新。

| 能力 | Longbridge | IBKR | yfinance | FMP | Alpha Vantage | SEC EDGAR | FRED |
|---|---|---|---|---|---|---|---|
| 实时推送行情 | ●（需美股行情权限） | ◐（需行情订阅 + TWS/Gateway） | ○（实验性 WebSocket，不纳入） | ○ | ○ | ○ | ○ |
| 行情快照 | ● | ● | ◐ 延迟 | ◐ 延迟/付费实时 | ◐ 延迟 | ○ | ○ |
| 逐笔 / 盘口 | ●/◐（视权限） | ◐（需 L2 订阅） | ○ | ○ | ○ | ○ | ○ |
| 历史 K 线 分钟级 | ◐ 有历史深度上限 | ◐ 节流严格 | ◐ 1m 约 30 天、5m/15m 约 60 天、1h 约 730 天 | ◐ 付费 | ◐ 付费/配额 | ○ | ○ |
| 历史 K 线 日/周/月 | ● | ● | ● 长历史 | ● | ◐ 免费配额小 | ○ | ○ |
| 指数行情（SPX/NDX/…） | ? 代码与覆盖未知 | ◐ 需指数行情权限 | ● 已验证代码 | ◐ | ? | ○ | ○ |
| 公司行动（拆股/分红） | ◐ | ◐ | ● | ● | ◐ | ◐ 间接（申报） | ○ |
| 基本面指标（市值、PE…） | ◐ | ◐ | ◐ 非官方 | ● | ● | ○（需自行计算） | ○ |
| 财务报表 | ○ | ○ | ◐ 约 4 年 | ● 标准化 | ● | ● 原始申报（XBRL），权威、point-in-time | ○ |
| 监管申报 | ○ | ○ | ○ | ◐ 索引 | ○ | ● | ○ |
| 宏观数据 | ○ | ○ | ○ | ◐ | ◐ | ○ | ● 含历史版本（ALFRED） |
| 认证 | App Key/Secret/Token | 本地网关 + 账户 | 无（非官方） | API Key | API Key | User-Agent（含邮箱） | API Key |
| 限流（文档值） | 约 10 次/秒 | 50 消息/秒；历史 60 次/10 分 | 无公开值（本机已出现 429） | 免费约 250 次/天 | 免费约 25 次/天 | 10 次/秒 | 约 120 次/分 |
| 稳定性/合规 | 正式 API | 正式 API | **非官方、无 SLA** | 正式 API | 正式 API | 官方公开 | 官方公开 |
| 本项目定位 | 主实时源；分钟线主源 | 预留 | 免费历史与指数；备份 | 基本面/标准化报表 | 备份 | 财报权威来源 | 宏观主源 |

已实测的唯一事实：24 个标的的 **yfinance 代码** 元数据（2026-11-07，Ticker.info）。yfinance 历史 K 线本身尚未实测。

---

## 3. Provider 接口设计

### 3.1 能力与接口

| Capability | 接口（`providers/base.py`） | 方法 | 返回 | 优先级类别 |
|---|---|---|---|---|
| `QUOTE_SNAPSHOT` | `QuoteSnapshotProvider` | `fetch_quotes(QuotesRequest)` | `FetchResult[Quote]` | QUOTE |
| `QUOTE_STREAM` | `QuoteStreamProvider` | `connect / subscribe / unsubscribe / messages()` | `Quote \| Trade \| OrderBook \| ConnectionEvent` 流 | QUOTE |
| `HISTORICAL_BARS` | `HistoricalBarsProvider` | `fetch_bars(BarsRequest)` | `FetchResult[Bar]` | BAR（可按 interval 细分） |
| `CORPORATE_ACTIONS` | `CorporateActionsProvider` | `fetch_corporate_actions(...)` | `FetchResult[CorporateAction]` | CORPORATE_ACTION |
| `FUNDAMENTALS` | `FundamentalsProvider` | `fetch_fundamentals(...)` | `FetchResult[FundamentalMetric]` | FUNDAMENTAL |
| `FINANCIAL_STATEMENTS` | `FinancialStatementsProvider` | `fetch_statements(...)` | `FetchResult[FinancialFact]` | FUNDAMENTAL → 0004 后独立 FINANCIAL_STATEMENT |
| `FILINGS` | `FilingsProvider` | `fetch_filings(...)` | `FetchResult[Filing]` | FILING |
| `MACRO_SERIES` | `MacroDataProvider` | `fetch_macro(MacroRequest)` | `FetchResult[MacroObservation]` | MACRO |

所有 Provider 共有：`descriptor`（`ProviderDescriptor`：code、能力声明、所需凭证字段名、可选 SDK 模块）、`verify() -> ProviderHealth`（必须真实调用；从不在未调用时报 OK）、`aclose()`。

### 3.2 关键约束

1. **声明即契约**：类定义时自动校验"声明的能力 == 实现的接口"，不一致直接 `TypeError`。
2. **能力细节可查询**：`CapabilitySpec` 记录资产类型、周期、延迟等级（REALTIME/DELAYED/END_OF_DAY）、各周期最大历史深度、是否含盘前盘后；`registry.candidates(capability, asset_type, interval)` 据此过滤。
3. **输入是已解析的供应商代码**：`SymbolRef(instrument_id, vendor_symbol, asset_type, verification, attributes)`，适配器不访问数据库、不查注册表。
4. **输出带血缘**：`FetchResult` 由多个 `RawBatch(raw: RawEnvelope, records)` 组成——每批记录都附带它所来自的原始响应；`raw_ref_id` 由入库层写 raw 后回填。无法提供的区间放在 `unavailable`，不得静默丢弃。
5. **全异步**：同步 SDK（yfinance、longport 同步上下文）用 `asyncio.to_thread` 包装。
6. **错误统一**（`errors.py`）：

| 错误 | 可重试 | 健康状态 | 典型来源 |
|---|---|---|---|
| `ProviderUnavailableError` | 是 | UNREACHABLE | 网络、超时、5xx |
| `RateLimitedError(retry_after)` | 是 | RATE_LIMITED | 429 |
| `QuotaExhaustedError` | 否（等窗口重置） | RATE_LIMITED | 免费日配额用尽 |
| `AuthenticationError` | 否 | MISSING_CREDENTIALS | Key 错误 |
| `PermissionDeniedError` | 否 | NO_PERMISSION | 无美股实时行情权限 |
| `NotSupportedError` | 否 | NOT_IMPLEMENTED | 周期/资产类型/深度超出能力 |
| `SymbolNotFoundError` | 否 | ERROR | 代码无效 → 映射标记 FAILED |
| `DataFormatError` | 否 | ERROR | 供应商改了格式 |
| `SdkNotInstalledError` | 否 | NOT_IMPLEMENTED | 未装 SDK extra |

### 3.3 Provider 注册表

`ProviderRegistry(config, settings)`：
- 可用性判定顺序：未启用 → 无适配器 → SDK 未安装 → 缺凭证 → 可用；每种都给出明确原因（`mdata providers status` 将直接展示）。
- 未启用的适配器**不会被 import**，坏掉的适配器不影响其它源。
- `candidates()` 只回答"谁能做"，**不排序**；排序是优先级解析器的职责。
- `create(code)` 在不可用时抛出带原因的异常（缺凭证时列出需配置的环境变量）。

---

## 4. 数据源优先级

### 4.1 机制
- 规则存于 `ref.source_priority`（数据库，可在线调整，**不写在代码里**），范围：数据类别 + 可选资产类型 / 标的 / 周期。
- 解析（`resolve_sources`）：取匹配规则中**最具体的一层**（标的 4 > 资产类型 2 > 周期 1），该层完全替代较宽泛的规则（可借此"排除"某源）；按 priority 排序得到回退链；再剔除调用方给出的不可用源（未启用、不健康、配额耗尽、映射 FAILED、能力不支持）。
- 不同数据源各自存一份（`md.*` 每源一行），优先级只决定**取数顺序**与 **curated 选优**，不覆盖任何源的数据。curated 选优：排除 INVALID → 按优先级 → 质量分兜底，并记录选中源及候选。

### 4.2 建议默认值（需审核；落地为 0004 中的数据变更或 CLI 调整）

| 类别 / 范围 | 建议回退链 | 理由 |
|---|---|---|
| QUOTE | longbridge → ibkr → yfinance（仅展示用，延迟） | 实时性 |
| BAR，分钟/小时 | longbridge → ibkr → yfinance → alpha_vantage | Longbridge 正式 API；yfinance 分钟历史短 |
| BAR，1d/1w/1mo | yfinance → longbridge → fmp → alpha_vantage | 长历史、免费；需与 longbridge 交叉验证 |
| BAR，INDEX | yfinance →（longbridge 实测确认指数覆盖后再加入） | Longbridge 指数代码未知 |
| CORPORATE_ACTION | fmp → yfinance → longbridge | 拆股分红明细完整度 |
| FINANCIAL_STATEMENT（0004 新增类别） | sec_edgar → fmp → alpha_vantage → yfinance | SEC 为原始申报、point-in-time 权威 |
| FUNDAMENTAL（供应商指标） | fmp → alpha_vantage → yfinance | 标准化指标覆盖面 |
| FILING | sec_edgar → fmp | 官方来源 |
| MACRO | fred → alpha_vantage | 官方、含历史版本 |

与当前种子（0002）的差异：日线改为 yfinance 优先、指数单独一层、拆分 FINANCIAL_STATEMENT、公司行动 FMP 优先。**未经你确认不会修改。**

---

## 5. 数据质量体系

### 5.1 检查项（按资产类型适用，读取 `AssetProfile`）

| 检查 | 规则 | 适用 | 严重级别 |
|---|---|---|---|
| 完整性 MISSING | 对照 `calendar.expected_bar_starts` 找缺失 K 线；供应商 `unavailable` 区间直接记缺失 | 全部（周期按 profile 是否有盘前盘后） | 少量 WARNING，大段 ERROR |
| 重复 DUPLICATE | 同 (标的, 源, 周期, 复权, 时间) 重复；同 vendor_trade_id 重复 | 全部 | WARNING（去重保留首条，记事件） |
| 时间戳 TIMESTAMP | 未来时间（> received_at + 容差）、乱序、非交易时段数据、K 线不在日历网格 | 全部 | ERROR / WARNING |
| OHLC 自洽 PRICE_ANOMALY | high ≥ max(open,close)、low ≤ min(open,close)、价格 > 0 | 全部（指数同样适用，单位为点） | ERROR |
| 跳价 PRICE_ANOMALY | \|收益率\| 超过资产类型阈值且无对应公司行动 | 全部，阈值：指数 < ETF < 股票 | WARNING |
| 盘口 PRICE_ANOMALY | bid > ask、spread 异常 | 仅 `expects_bid_ask`（**指数不检查**） | WARNING |
| 成交量 VOLUME | 负数；相对滚动中位数暴增（默认 20 倍）；有成交价但量为 0 | 仅 `expects_volume`（**指数不检查**） | WARNING |
| 延迟 LATENCY | `received_at − source_ts` 超阈值；实时流无消息超时 | 实时数据；指数阈值放宽 | WARNING |
| 交叉验证 CROSS_SOURCE | 同一时点多源收盘价偏差 > 容差（股票 0.5%、ETF 0.3%、指数 0.2%） | 有 ≥2 源时 | WARNING，写 `dq.cross_validations` |
| 映射有效性 | `SymbolNotFoundError` → 映射标记 FAILED | 全部 | ERROR |

注：成交量异常复用 `PRICE_ANOMALY` 还是新增 `VOLUME_ANOMALY` 检查类型，见 §6 迁移评估（建议新增，需改 CHECK 约束）。

### 5.2 状态与评分
- 记录状态（`status_for`）：任一 ERROR/CRITICAL → INVALID；任一 WARNING → SUSPECT；否则 VALID。INVALID 不进入 curated。
- 可信度评分（`combine_score`，0–100）= 30% 完整性 + 35% 有效性 + 15% 及时性 + 20% 一致性；记录级写 `quality_score`，窗口级写 `dq.quality_scores`（按源×标的×类别×周期）。
- 阈值按资产类型配置（`DEFAULT_THRESHOLDS`），为初始值，3B 起用真实数据校准。

### 5.3 血缘追踪
```
ops.ingestion_runs (run_id, 任务, 参数, 开始/结束, 状态)       ← 计划 0004
   └─ raw.payloads (raw_id, run_id*, source, endpoint, 请求参数, 原文, sha256, received_at)
         └─ md.* / fund.* / macro.* (raw_ref_id → raw_id, source_ts, received_at, quality_*)
               └─ md.bar_revisions（值变化前的旧版本）
               └─ curated.*（selected_source + selection 候选与原因）
   dq.events / dq.cross_validations 通过 record_ref 指回具体记录
```
任一 curated 值都能追溯：选自哪个源 → 哪条 normalized 记录 → 哪个原始响应 → 哪次采集任务。原始数据只追加，可重新标准化、重新计算。

---

## 6. 数据库：是否需要新迁移

**Phase 3A 不新增迁移**（只做设计与接口）。3B 开始实施时需要 **0004**，原因如下：

| 变更 | 原因 | 不做的后果 |
|---|---|---|
| 新 schema `ops`：`ops.ingestion_runs` | 记录每次采集任务（调度、参数、结果、错误），血缘起点 | 无法回答"这条数据是哪次任务取的、那次是否失败" |
| `ops.ingestion_watermarks`（标的×源×类别×周期 → 已完成到的时间） | 增量采集、重启续传、避免重复请求 | 每次重启全量重拉，浪费配额 |
| `ops.quota_usage`（源×窗口 → 已用次数） | 免费日配额（FMP 250、AV 25）跨重启持久 | 重启后计数清零导致超额被封 |
| `raw.payloads.run_id`（FK → ops.ingestion_runs） | 血缘完整 | 原始数据无法关联任务 |
| `DataCategory` 增加 `FINANCIAL_STATEMENT`（更新 source_priority、dq 表 CHECK） | 报表与供应商指标需要不同优先级（SEC vs FMP） | 只能共用 FUNDAMENTAL 一套优先级 |
| `CheckType` 增加 `VOLUME_ANOMALY`（更新 dq.events CHECK） | 成交量异常与价格异常分开统计 | 质量报表混在一起 |
| 优先级默认值调整（数据变更） | 见 §4.2，需你确认 | 维持 0002 的种子 |

3D 另需 **0005**：`fund.fundamental_metrics`（供应商指标快照，point-in-time：as_of + knowledge_time）。原因：估值与泡沫风险需要市值、股本、PE 等时间序列，它们不是申报报表事实，不能塞进 `fund.financial_facts`。

所有迁移遵守既有规则：不改 0001–0003；升级/降级/再升级测试；正式库与测试库都验证。

---

## 7. 配置设计

| 配置 | 位置 | 内容 | 环境差异 |
|---|---|---|---|
| 秘钥 | 环境变量（dev 用 `.env`，prod 用服务器环境变量/密钥管理） | API Key、Token、DB URL | 绝不进仓库/YAML |
| 供应商运行参数 | `config/providers.yaml` | enabled、adapter、plan、限流（含 persistent 日配额）、重试、超时、limit_basis（documented/assumed/observed） | prod 可通过路径覆盖（3B 增加 `PROVIDERS_CONFIG` 设置项） |
| 能力声明 | 各适配器 `ProviderDescriptor`（代码） | 能力、资产类型、周期、历史深度、所需凭证字段名 | 无 |
| 数据源优先级 | `ref.source_priority`（数据库） | 按类别/资产类型/标的/周期 | 各环境独立数据 |
| 采集计划（3B） | `config/collection.yaml` | 任务、周期、cron、标的范围（引用监控列表名） | dev 可缩小范围 |
| 质量阈值 | `quality/base.py` 默认值 → 3B 可移入配置 | 按资产类型 | — |

当前 `providers.yaml`：除 `internal` 外**全部 disabled、无适配器**（有测试保证），任何供应商在对应阶段实现并 `verify()` 通过前不会被调用。

---

## 8. 测试计划

| 层级 | 内容 | 何时运行 | 是否联网 |
|---|---|---|---|
| 架构测试 | 依赖方向、SDK 隔离、只依赖契约模块 | 每次 | 否 |
| 接口/契约单测（3A 已完成 26 项） | 能力声明一致性、请求校验、错误分类、注册表可用性原因、配置校验（无秘钥、日配额持久化、全部默认禁用）、优先级解析、质量评分与状态 | 每次 | 否 |
| 适配器解析单测（3B 起） | 用**真实接口录制的原始响应**（从 raw.payloads 导出、标注来源与日期）测试解析；不手工编造行情 | 每次 | 否 |
| 适配器契约集成测试（3B 起） | `tests/contracts/provider_contract.py`：血缘、K 线落在日历网格、无重复、有序、窗口内、健康检查真实 | 有凭证时；无凭证 skip 并说明缺什么 | 是（真实 API） |
| 入库集成测试 | raw→normalized→dq 写入、幂等 upsert、修订归档、水位续传、配额持久化 | 每次（pqp_test） | 否 |
| 运行时测试（3C） | 断线重连（注入断开）、看门狗、限流器、重试退避、优雅停止（SIGTERM）、监控列表热更新 | 每次（本地模拟连接层，不伪造行情值） | 否 |
| 冒烟/验收（每阶段末） | 真实采集少量标的 → 质量报告 → 交叉验证报告 | 手动 | 是 |

约束：测试替身（`tests/unit/fake_providers.py`）只用于验证接口与流程，返回值固定为明显的假值，**永不写入正式库**。

---

## 9. 后续实施方案

### Phase 3B：采集基础设施 + 第一个历史数据源（yfinance）
1. 迁移 0004（§6），正式库与测试库验证。
2. 运行时组件：令牌桶 RateLimiter（含持久化日配额）、RetryPolicy（按错误类型）、熔断（连续失败暂停源）、raw 写入器。
3. `YFinanceProvider`：HISTORICAL_BARS（1m–1mo）、CORPORATE_ACTIONS；`verify()` 实测；把 yfinance 时间标签转换为日历约定的 `bar_start_ts`；429 → RateLimitedError。
4. `HistoryService`：映射解析 → 优先级回退 → 取数 → raw → 质量检查 v1（完整性、重复、时间戳、OHLC、跳价、成交量）→ upsert → 水位。
5. CLI：`mdata providers status|verify`、`mdata history fetch|backfill`、`mdata quality report`。
6. 验收：24 个标的日线（尽可能长）+ 近期 1m/5m/15m/1h，质量报告，实测 yfinance 各周期真实历史深度并回写能力矩阵。

### Phase 3C：实时行情（Longbridge）与常驻采集进程
前置：你提供 Longbridge 凭证并确认账户行情权限。
1. `LongbridgeProvider`：verify（凭证、权限、各标的代码）→ 更新映射验证状态（含 6 个指数代码实测）。
2. QUOTE_STREAM / QUOTE_SNAPSHOT / HISTORICAL_BARS；`StreamSupervisor`（看门狗、指数退避重连、重新订阅、监控列表差量订阅）。
3. 进程内 EventBus（遵守 §1.3 投递策略）、QuotePersister（批量）、实时质量（延迟、跳价、盘口）。
4. `pqp.services.collector`：调度器 + 实时 + 优雅停止 + 健康上报；`mdata monitor`（终端行情监控，作为订阅服务的一个消费者）。
5. Longbridge 与 yfinance 日线/分钟线交叉验证；curated 选优（bars、latest_quotes）第一版。

### Phase 3D：基本面、申报与宏观
前置：`SEC_USER_AGENT`、`FMP_API_KEY`、`FRED_API_KEY`（`ALPHAVANTAGE_API_KEY` 可选）。
1. 迁移 0005（`fund.fundamental_metrics`）。
2. `SecEdgarProvider`：CIK 实测（更新 13 个 CIK 验证状态）、filings、XBRL companyfacts → `fund.financial_facts`（point-in-time：filed/accepted 时间）。
3. `FmpProvider`：标准化报表、供应商指标、公司行动；与 SEC 交叉验证关键科目（营收、净利润、股本）。
4. `FredProvider`：宏观序列 + ALFRED 历史版本 → `macro.*`。
5. `AlphaVantageProvider`：仅作备份，严格遵守日配额。
6. 指数/ETF 不请求公司财报（由 AssetProfile 拦截）。
IBKR：保持预留，直到有可用的 TWS/Gateway 与账户；不在 Phase 3 接入实盘或下单接口。

---

## 10. 风险与待确认

1. **yfinance 为非官方接口**，本机已出现 429，可能随时失效；它只作为免费历史源，并设计了回退与交叉验证。
2. **Longbridge 指数覆盖未知**；若不支持，指数实时数据需要其他方案（IBKR 指数权限或延迟数据）。
3. **限流数值均为文档值或保守假设**，3B–3D 以实测更新 `limit_basis: observed`。
4. 优先级默认值调整（§4.2）需要你确认。
5. 0004 中新增 `FINANCIAL_STATEMENT`、`VOLUME_ANOMALY` 两个枚举值需要你确认。


---

## 11. Phase 3B 实施记录（yfinance 历史行情）

### 11.1 新增模块

| 模块 | 作用 |
|---|---|
| `providers/yahoo.py` | `YahooFinanceProvider`：HISTORICAL_BARS（1m/5m/15m/1h/1d/1w/1mo）+ CORPORATE_ACTIONS；SDK 懒加载；错误映射；日历对齐 |
| `market_data/resilience.py` | 多窗口滑动限流、指数退避重试（含 jitter、retry_after）、熔断 |
| `market_data/history/service.py` | `HistoryService`：优先级 → 映射 → 窗口（全量/增量）→ 取数 → raw → upsert → 质量 → dq；单标的独立事务 |
| `market_data/history/store.py` | raw 写入、幂等 upsert（`IS DISTINCT FROM` 才更新）、质量状态、dq 事件/评分、provider 健康 |
| `market_data/history/query.py` | 统一读取视图：symbol / timestamp / OHLCV / adjusted_close / price_basis / source / collected_at |
| `market_data/quality/bar_checks.py` | K 线质量检查（见 11.4） |
| `cli/market_data_cli.py` | `mdata providers status|verify`、`mdata history fetch|show`、`mdata quality report` |

接口扩展（向后兼容）：`CapabilitySpec.adjustments`（声明可提供的价格口径）、`BarsRequest.also_adjustments`（同一响应中顺带返回的其它口径）。

### 11.2 价格口径（已用真实数据验证）

| Yahoo 字段 | 实际口径 | 存储 `md.bars.adjustment` |
|---|---|---|
| Open/High/Low/Close/Volume | **已按拆股调整**（NVDA 2024-06-07 收盘返回 ≈120，而非拆股前实际 ≈1208） | `SPLIT` |
| Adj Close | 拆股 + 分红调整 | `SPLIT_DIVIDEND`（只有 close，其它字段为空） |
| 指数点位 | 不调整 | `NONE` |

- yfinance **不提供未复权（NONE）股票/ETF 价格**；适配器对这类请求直接报 `NotSupportedError`，绝不把拆股调整价标成原始价。
- 原始价格可由 `SPLIT` 价格 × 之后的拆股比例推导（`ref.corporate_actions` 已存拆股），属于后续 curated 层的派生计算，本阶段未做。
- 分红金额同为拆股调整后金额（`details.amount_basis = split_adjusted`）。
- 盘中数据只存 `SPLIT`（不存 Adj Close）。

### 11.3 时间对齐
- 日线：Yahoo 标签为当地午夜 → 换算为该交易日常规开盘时间（UTC）；原始标签存 `source_ts`。
- 周线：Yahoo 以周一为标签 → 该 ISO 周首个交易日开盘；月线：每月 1 日 → 当月首个交易日开盘。
- Yahoo 对日线以上的起止日期按交易所当地日期解释，适配器请求时两端各放宽 1 天，再按 `bar_start_ts` 精确过滤，避免边界交易日丢失。
- 未结束的 K 线 `is_final = false`，下次增量会重新取回并更新。

### 11.4 质量检查（按 AssetProfile 适用）
完整性（价格/成交量字段）、OHLC 逻辑与正价、重复、日历一致性（节假日/非网格/未来时间）、缺失交易日（连续缺口合并，>3 根为 ERROR；首根 K 线之前的上市前区间不计缺失）、异常涨跌（指数 < ETF < 股票阈值，拆股日豁免）、成交量（负值、交易日零成交、相对 20 日中位数 20 倍暴增；指数不检查）、复权口径（SPLIT_DIVIDEND/SPLIT 比值应 ≤1 且随时间不减）。结果：记录级 `quality_status/quality_score`、`dq.events`、窗口级 `dq.quality_scores`。

### 11.5 未建迁移时的临时做法（0004 待审核）

| 需求 | 当前做法 | 0004 后 |
|---|---|---|
| 增量水位 | 取已存 K 线 `max(bar_start_ts)`，从最后一根重取 | `ops.ingestion_watermarks` |
| 采集运行记录 | CLI 输出 + JSON 报告 `data/runs/*.json`（git 忽略） + `dq.events` 记录失败 | `ops.ingestion_runs`，`raw.payloads.run_id` |
| 成交量异常类型 | `PRICE_ANOMALY` + `details.kind = "volume"` | 新增 `VOLUME_ANOMALY` |
| 日配额持久化 | yfinance 无日配额，不需要；持久化窗口目前仅内存并告警 | `ops.quota_usage` |
